"""LoRA training for a Gemma 4 QAT (w4a16, compressed-tensors) checkpoint on prompt/target steps. Runs on the pod.

    python train_lora.py --model <dir with config.json + model*.safetensors> --kit <kit dataset dir> --out <dir>
        [--tiers native,external_A,external_B] [--max-context 8192] [--max-examples 6000] [--attempts-per-issue 1]
        [--rank 16] [--alpha 16] [--lr 1e-4] [--accum 8] [--save-every 100] [--val-frac 0.02] [--mode gate|train]

Data: the kit's steps (lora_data.iter_steps): `prompt` is the full rendered history in the Gemma 4 chat template
(starts with <bos>, tokenized with add_special_tokens=False), the target is `completion_token_ids`; native steps
carry `prompt_token_ids` as served, which are used as they are. Loss is on the target only.

The base is the exact served checkpoint, its packed 4-bit weights dequantized to bf16, so the adapter is trained on
the weights it will be served with. The loader, the chunked loss and the key remapping on export follow
`e4b_train.py` in dmitriigluzdov/gemma-4-serving-and-lora-verification-kit (Apache License 2.0, Dmitrii Gluzdov);
this file is a modified version of that trainer (other data, sampling, schedule, checkpoints, no L4 memory path).

`--mode gate` loads the base, checks its loss on a few native steps (the base should predict a Gemma model's own
turns well: a wrong load shows as a loss of 5+ nats), takes two updates, exports and reloads an adapter.
"""
import argparse, hashlib, json, math, random, re, sys, time
from pathlib import Path

import torch
from torch import nn
from torch.nn import functional as F
from torch.utils.checkpoint import checkpoint
from safetensors import safe_open
from safetensors.torch import save_file, load_file

A = argparse.ArgumentParser()
A.add_argument("--model", type=Path, required=True)
A.add_argument("--kit", type=Path, required=True)
A.add_argument("--out", type=Path, required=True)
A.add_argument("--tiers", default="native,external_A,external_B")
A.add_argument("--whole", type=Path, action="append", default=[], help="whole-trajectory rows from build_whole.py (one pass trains every step); replaces the per-step kit rows unless --tiers is also wanted via --with-steps")
A.add_argument("--with-steps", action="store_true", help="with --whole: also use the per-step kit rows of --tiers")
A.add_argument("--exclude-repos", type=Path, help="JSON list of owner/name (lower case): trajectories from these repositories are left out")
A.add_argument("--max-context", type=int, default=8192)
A.add_argument("--precompact", type=int, default=0,
               help="with --whole: keep each trajectory only up to the first model call whose prompt reaches this many "
                    "tokens (the scorer compacts the history before the next call; 14336 there). 0 = keep everything")
A.add_argument("--max-examples", type=int, default=6000)
A.add_argument("--attempts-per-issue", type=int, default=1)
A.add_argument("--native-repeat", type=int, default=1, help="how many times each native step is used per pass")
A.add_argument("--rank", type=int, default=16)
A.add_argument("--alpha", type=float, default=16)
A.add_argument("--dropout", type=float, default=0.05)
A.add_argument("--lr", type=float, default=1e-4)
A.add_argument("--accum", type=int, default=8)
A.add_argument("--epochs", type=float, default=1.0)
A.add_argument("--save-every", type=int, default=100, help="optimizer updates between exported checkpoints")
A.add_argument("--val-frac", type=float, default=0.02)
A.add_argument("--val-max", type=int, default=120)
A.add_argument("--targets", choices=["all", "attn"], default="all")
A.add_argument("--served-name", default="google/gemma-4-E4B-it-qat-w4a16-ct")
A.add_argument("--mode", choices=["gate", "train"], default="train")
A.add_argument("--seed", type=int, default=42)
A.add_argument("--device", default="cuda", help="cuda on the pod; mps or cpu only for a small local gate run")
A.add_argument("--dtype", choices=["bf16", "f16", "f32"], default="bf16")
A.add_argument("--gate-context", type=int, default=0, help="gate mode: cap on the example length used (0 = longest)")
A.add_argument("--shard", type=int, default=0, help="spread the decoder layers over this many CUDA devices visible to this process (24 GB cards: 2); 0 = one device")
A.add_argument("--chunk-attn", action="store_true", help="head-dim-512 (global) layers attend 128 queries at a time, as the kit's trainer does: needed on 24 GB cards")
A.add_argument("--max-hours", type=float, default=0, help="train mode: after this much wall clock, export a checkpoint and stop (a killed Kaggle session keeps no output)")
A.add_argument("--world", type=int, default=1, help="number of trainer processes sharing every update (each on its own GPUs); gradients are summed over them")
A.add_argument("--rank-id", type=int, default=0, help="this process's index among --world; only 0 validates and saves")
A.add_argument("--port", type=int, default=29517)
A.add_argument("--init-adapter", type=Path, help="exported checkpoint directory to continue from (a later session of the same run)")
A.add_argument("--skip-rows", type=int, default=0, help="rows at the head of the shuffled order to move to the back: what the run being continued already used")
a = A.parse_args()
a.out.mkdir(parents=True, exist_ok=True)
START = time.time()
DEV = a.device
SOFTCAP = None  # set from the checkpoint's config in load_base
DT = {"bf16": torch.bfloat16, "f16": torch.float16, "f32": torch.float32}[a.dtype]
if a.shard == 1:
    a.shard = 0


def mem_gb(peak=False):
    if DEV != "cuda":
        return None
    f = torch.cuda.max_memory_allocated if peak else torch.cuda.memory_allocated
    if a.shard:
        return [round(f(i) / 2**30, 1) for i in range(a.shard)]
    return round(f() / 2**30, 1)


def layer_counts(n):
    """Decoder layers per device. Device 0 also holds the two embedding tables (about 7 of E4B's 15 GB), so it
    gets fewer layers."""
    first = round(n / a.shard * 0.48)  # tg3: 0.6 left device 0 at 20.6 of 22.5 GB on a 22k-token row, device 1 at 16.1
    rest, k = n - first, a.shard - 1
    return [first] + [rest // k + (1 if i < rest % k else 0) for i in range(k)]


def param_dev(name, n_layers):
    if not a.shard:
        return DEV
    m = re.match(r"model\.layers\.(\d+)\.", name)
    if not m:
        return "cuda:0"
    i, d = int(m.group(1)), 0
    for d, c in enumerate(layer_counts(n_layers)):
        if i < c:
            break
        i -= c
    return f"cuda:{d}"


MASK_CACHE = {}  # (id(mask), device) -> (mask, copy): the two attention masks are copied to each device once per example


def install_shard_hooks(base):
    """Each layer moves its inputs to its own device (the model already moves shared key/value states itself)."""
    def mover(dev):
        def mv(o):
            if torch.is_tensor(o):
                return o if o.device == dev else o.to(dev)
            if isinstance(o, tuple):
                return tuple(mv(v) for v in o)
            if isinstance(o, list):
                return [mv(v) for v in o]
            return o

        def pre(mod, args, kwargs):
            kw = {}
            for k, v in kwargs.items():
                if k == "attention_mask" and torch.is_tensor(v) and v.device != dev:
                    key = (id(v), dev)
                    if key not in MASK_CACHE:
                        MASK_CACHE[key] = (v, v.to(dev))
                    kw[k] = MASK_CACHE[key][1]
                elif k == "shared_kv_states":
                    kw[k] = v
                else:
                    kw[k] = mv(v)
            return mv(args), kw
        return pre
    devs = []
    for layer in base.model.layers:
        dev = next(layer.parameters()).device
        devs.append(str(dev))
        layer.register_forward_pre_hook(mover(dev), with_kwargs=True)
    base.model.norm.register_forward_pre_hook(mover(next(base.model.norm.parameters()).device), with_kwargs=True)
    emit("sharded", layers_per_device={d: devs.count(d) for d in sorted(set(devs))})


CHUNK_ABOVE = 4096  # sequences up to this length use the stock attention on layers whose head dimension allows it


def chunked_attention(module, q, k, v, attention_mask, dropout=0.0, scaling=None, sliding_window=None, **kw):
    """Attention in slices of queries, each slice checkpointed, so no L x L matrix is ever held: the fused kernels
    do not cover E4B's global layers (head dimension 512), and without them a 22k-token row needs ~8 GB per
    attention matrix. A slice of queries [lo, hi) only needs the keys before hi (causal), and on a sliding-window
    layer only the last `sliding_window` of those; the mask slice keeps the exact pattern. After `chunked` in the
    kit's e4b_train.py (Dmitrii Gluzdov, Apache 2.0), which slices the global layers only."""
    from transformers.integrations.sdpa_attention import sdpa_attention_forward
    L = q.shape[-2]
    if q.shape[-1] <= 256 and L <= CHUNK_ABOVE:
        return sdpa_attention_forward(module, q, k, v, attention_mask, dropout=dropout, scaling=scaling,
                                      sliding_window=sliding_window, **kw)
    assert dropout == 0 and L == k.shape[-2] and q.shape[0] == 1
    assert attention_mask is not None or not sliding_window or L <= sliding_window  # no mask means plain causal
    if k.shape[1] != q.shape[1]:
        factor = q.shape[1] // k.shape[1]
        k = k.repeat_interleave(factor, 1); v = v.repeat_interleave(factor, 1)

    def attend(x, y, z, m):
        return F.scaled_dot_product_attention(x, y, z, attn_mask=m, dropout_p=0.0, is_causal=False, scale=scaling)
    outs, step = [], (1024 if sliding_window else 256)
    for lo in range(0, L, step):
        hi = min(lo + step, L)
        klo = max(0, lo - sliding_window - 1) if sliding_window else 0
        mask = (attention_mask[:, :, lo:hi, klo:hi] if attention_mask is not None else
                torch.arange(klo, hi, device=q.device)[None, None, None, :] <= torch.arange(lo, hi, device=q.device)[None, None, :, None])
        args = (q[:, :, lo:hi], k[:, :, klo:hi], v[:, :, klo:hi], mask)
        outs.append(checkpoint(attend, *args, use_reentrant=False) if torch.is_grad_enabled() else attend(*args))
    return torch.cat(outs, dim=2).transpose(1, 2).contiguous(), None


def sync(params, stop=False, what="grad"):
    """--world > 1: every process ends up with the sum of all processes' gradients (what="grad"), or with process
    0's weights (what="weights"). Returns True if any process asked to stop."""
    if a.world == 1:
        return stop
    import torch.distributed as dist
    if what == "grad":
        parts = [(p.grad if p.grad is not None else torch.zeros_like(p)).detach().flatten().float().cpu() for p in params]
    else:
        parts = [(p.data.detach().flatten().float().cpu() if a.rank_id == 0 else torch.zeros(p.numel())) for p in params]
    flat = torch.cat(parts + [torch.tensor([1.0 if stop else 0.0])])
    dist.all_reduce(flat)
    i = 0
    for p in params:
        n = p.numel(); t = flat[i:i + n].view_as(p).to(device=p.device, dtype=p.dtype); i += n
        if what == "grad":
            p.grad = t
        else:
            p.data.copy_(t)
    return bool(flat[-1] > 0)
torch.manual_seed(a.seed); random.seed(a.seed)


def emit(stage, **kw):
    row = {"stage": stage, "seconds": round(time.time() - START, 1), **kw}
    print(json.dumps(row), flush=True)
    with (a.out / "log.jsonl").open("a") as f:
        f.write(json.dumps(row) + "\n")


# ---------------------------------------------------------------- base model
def load_base():
    from accelerate import init_empty_weights
    from transformers import Gemma4TextConfig, Gemma4ForCausalLM
    from compressed_tensors.compressors.pack_quantized import PackedQuantizationCompressor
    from compressed_tensors.quantization import QuantizationScheme

    raw = json.loads((a.model / "config.json").read_text())
    cfg = Gemma4TextConfig(**raw["text_config"]); cfg._attn_implementation = "sdpa"; cfg.use_cache = False
    global SOFTCAP
    SOFTCAP = getattr(cfg, "final_logit_softcapping", None)
    if a.chunk_attn:
        from transformers.modeling_utils import ALL_ATTENTION_FUNCTIONS
        ALL_ATTENTION_FUNCTIONS.register("sdpa", chunked_attention)
    n_layers = cfg.num_hidden_layers
    with init_empty_weights():
        base = Gemma4ForCausalLM(cfg)
    schemes = [QuantizationScheme(**g) for g in raw["quantization_config"]["config_groups"].values()]
    assert len(schemes) == 1, len(schemes)
    shards = sorted(a.model.glob("model*.safetensors"))
    assert shards, f"no model*.safetensors in {a.model}"
    where = {}
    handles = [safe_open(s, framework="pt", device="cpu") for s in shards]
    for h in handles:
        for k in h.keys():
            where[k] = h
    keys = set(where)
    n_packed = n_dense = 0
    for name, p in list(base.named_parameters()):
        if name == "lm_head.weight":
            continue
        source = "model.language_model." + name.removeprefix("model.")
        parent, attr = name.rsplit(".", 1)
        if source in keys:
            w = where[source].get_tensor(source); n_dense += 1
        else:
            stem = source.removesuffix(".weight")
            state = {n.rsplit(".", 1)[-1]: where[n].get_tensor(n) for n in keys if n.startswith(stem + ".")}
            assert "weight_packed" in state, source
            w = PackedQuantizationCompressor.decompress(state, schemes[0])["weight"]; n_packed += 1
        assert tuple(w.shape) == tuple(p.shape), (name, w.shape, p.shape)
        setattr(base.get_submodule(parent), attr, nn.Parameter(w.to(device=param_dev(name, n_layers), dtype=DT), requires_grad=False))
    base.lm_head.weight = base.model.embed_tokens.weight
    n_buf = 0
    for name, buf in list(base.named_buffers()):
        source = "model.language_model." + name.removeprefix("model.")
        parent, attr = name.rsplit(".", 1)
        if source in keys:
            value = where[source].get_tensor(source); assert tuple(value.shape) == tuple(buf.shape); n_buf += 1
        else:
            assert attr in base.get_submodule(parent)._non_persistent_buffers_set, ("missing persistent buffer", name)
            value = buf
        setattr(base.get_submodule(parent), attr, value.to(param_dev(name, n_layers)))
    assert all(not p.is_meta and p.device.type == DEV for p in base.parameters())
    base.requires_grad_(False)
    emit("base_loaded", packed=n_packed, dense=n_dense, buffers=n_buf, shards=len(shards),
         params=sum(p.numel() for p in base.parameters()), gpu_gb=mem_gb())
    return base


def nll(base, ids, spans, backward=False, denom=1):
    """Mean negative log-likelihood of the tokens inside `spans` ([start, end) pairs) given everything before each;
    the logits are built 256 targets at a time."""
    MASK_CACHE.clear()
    x = torch.tensor([ids], device=DEV)
    pos = torch.tensor([t for s, e in spans for t in range(s, e)], device=DEV)
    assert len(pos) and int(pos.min()) >= 1 and int(pos.max()) < len(ids)
    hidden = base.model(input_ids=x, use_cache=False).last_hidden_state[0]
    h, target = hidden[pos - 1], x[0, pos]

    def ce(hh, yy):
        logits = F.linear(hh, base.lm_head.weight)
        logits = SOFTCAP * torch.tanh(logits / SOFTCAP) if SOFTCAP else logits  # Gemma's final logit soft-cap
        return F.cross_entropy(logits.float(), yy, reduction="sum")

    total = 0.0
    for i in range(0, len(target), 256):
        hh, yy = h[i:i + 256], target[i:i + 256]
        total = total + (checkpoint(ce, hh, yy, use_reentrant=False) if backward else ce(hh, yy))
    result = total / len(target)
    if backward:
        (result / denom).backward()
    MASK_CACHE.clear()
    return float(result.detach())


def nll_tokens(base, ids, spans):
    """Negative log-likelihood of each token inside `spans`, in order (no gradient): what a served model can be asked
    for one position at a time."""
    MASK_CACHE.clear()
    x = torch.tensor([ids], device=DEV)
    pos = torch.tensor([t for s, e in spans for t in range(s, e)], device=DEV)
    hidden = base.model(input_ids=x, use_cache=False).last_hidden_state[0]
    h, target = hidden[pos - 1], x[0, pos]
    out = []
    for i in range(0, len(target), 256):
        logits = F.linear(h[i:i + 256], base.lm_head.weight)
        logits = SOFTCAP * torch.tanh(logits / SOFTCAP) if SOFTCAP else logits
        out += F.cross_entropy(logits.float(), target[i:i + 256], reduction="none").tolist()
    MASK_CACHE.clear()
    return out


def n_targets(e):
    return sum(b - a for a, b in e["spans"])


# ---------------------------------------------------------------- data
def is_val(issue):
    return int(hashlib.sha256(str(issue).encode()).hexdigest(), 16) % 10_000 < a.val_frac * 10_000


def read_whole():
    """Rows of build_whole.py, cut at --max-context (spans that do not fit whole are dropped)."""
    banned = set(json.loads(a.exclude_repos.read_text())) if a.exclude_repos else set()
    rows, n_banned, n_cut, n_pre = [], 0, 0, 0
    for path in a.whole:
        for line in path.open():
            r = json.loads(line)
            if r["repo"] in banned:
                n_banned += 1; continue
            if a.precompact:
                k = next((i for i, sp in enumerate(r["spans"]) if sp[0] >= a.precompact), None)
                if k is not None and k + 1 < len(r["spans"]):
                    r["spans"] = r["spans"][:k + 1]; r["ids"] = r["ids"][:r["spans"][-1][1]]; n_pre += 1
            if len(r["ids"]) > a.max_context:
                r["ids"] = r["ids"][:a.max_context]; r["spans"] = [s for s in r["spans"] if s[1] <= a.max_context]; n_cut += 1
            if r["spans"]:
                rows.append({"ids": r["ids"], "spans": r["spans"], "tier": r["tier"], "issue": r["issue"]})
    emit("whole_read", rows=len(rows), left_out_by_repo=n_banned, cut_at_max_context=n_cut, cut_before_compaction=n_pre,
         actions=sum(len(r["spans"]) for r in rows), tokens=sum(len(r["ids"]) for r in rows))
    return rows


def build_examples(tok):
    whole = read_whole() if a.whole else []
    pool, skipped = [], 0
    tiers = tuple(t for t in a.tiers.split(",") if t) if (not a.whole or a.with_steps) else ()
    if tiers:
        sys.path.insert(0, str(a.kit))
        from lora_data import iter_steps
    for tier in tiers:
        per_issue = None if tier == "native" else a.attempts_per_issue
        for s in iter_steps(a.kit, tiers=(tier,), max_context_tokens=a.max_context, max_attempts_per_issue=per_issue):
            comp = s.get("completion_token_ids")
            if not comp:
                skipped += 1; continue
            pool.append((tier, s))
        emit("tier_read", tier=tier, steps=len(pool))
    # split by issue so no task has steps on both sides
    rng = random.Random(a.seed)
    train_steps = [(t, s) for t, s in pool if not is_val(s["issue"])]
    val_steps = [(t, s) for t, s in pool if is_val(s["issue"])]
    native = [x for x in train_steps if x[0] == "native"]
    other = [x for x in train_steps if x[0] != "native"]
    rng.shuffle(other)
    budget = max(0, a.max_examples - len(native) * a.native_repeat - sum(not is_val(w["issue"]) for w in whole))
    keep = native * a.native_repeat + other[:budget]
    rng.shuffle(val_steps)
    val_steps = val_steps[:a.val_max]

    def enc(tier, s):
        p = s.get("prompt_token_ids") or tok(s["prompt"], add_special_tokens=False)["input_ids"]
        ids = list(p) + list(s["completion_token_ids"])
        return {"ids": ids, "spans": [[len(p), len(ids)]], "tier": tier, "issue": s["issue"]}

    train = [e for e in (enc(t, s) for t, s in keep) if len(e["ids"]) <= a.max_context]
    val = [e for e in (enc(t, s) for t, s in val_steps) if len(e["ids"]) <= a.max_context]
    w_train = [w for w in whole if not is_val(w["issue"])][:a.max_examples]
    w_val = [w for w in whole if is_val(w["issue"])]
    rng.shuffle(w_val)
    train += w_train; val += w_val[:a.val_max]
    rng.shuffle(train)
    kinds = sorted({e["tier"] for e in train})
    emit("data", step_pool=len(pool), skipped_no_target_ids=skipped, train=len(train), val=len(val),
         train_tokens=sum(len(e["ids"]) for e in train), target_tokens=sum(n_targets(e) for e in train),
         longest=max(len(e["ids"]) for e in train), by_tier={t: sum(e["tier"] == t for e in train) for t in kinds},
         bos_ok=all(e["ids"][0] == tok.bos_token_id for e in train[:200]))
    return train, val


# ---------------------------------------------------------------- export
def save_adapter(model, path):
    path.mkdir(parents=True, exist_ok=False)
    model.save_pretrained(path, safe_serialization=True)
    tensors = load_file(path / "adapter_model.safetensors")
    # the text stack is trained as model.layers.*; the served multimodal checkpoint names it model.language_model.layers.*
    mapped = {n.replace("base_model.model.model.layers.", "base_model.model.model.language_model.layers."):
              t.to(torch.bfloat16).contiguous() for n, t in tensors.items()}
    assert all("model.language_model.layers." in n for n in mapped)
    save_file(mapped, path / "adapter_model.safetensors")
    cfg = json.loads((path / "adapter_config.json").read_text())
    cfg.update(base_model_name_or_path=a.served_name, task_type="CAUSAL_LM", inference_mode=True)
    cfg["target_modules"] = [n.replace("model.layers.", "model.language_model.layers.") for n in cfg["target_modules"]]
    (path / "adapter_config.json").write_text(json.dumps(cfg, indent=2) + "\n")
    return {"path": str(path), "tensors": len(mapped), "params": sum(t.numel() for t in mapped.values()),
            "bytes": (path / "adapter_model.safetensors").stat().st_size}


def main():
    from transformers import AutoTokenizer
    from peft import LoraConfig, get_peft_model, set_peft_model_state_dict
    emit("start", args={k: str(v) for k, v in vars(a).items()}, gpu=torch.cuda.get_device_name(0) if DEV == "cuda" else DEV,
         gpu_gb=round(torch.cuda.get_device_properties(0).total_memory / 2**30) if DEV == "cuda" else None)
    tok = AutoTokenizer.from_pretrained(a.model, local_files_only=True)
    train, val = build_examples(tok)
    base = load_base()
    if a.shard:
        install_shard_hooks(base)  # before the first forward pass; the hooks sit on the layers, which PEFT keeps
    pat = (r"model\.layers\.\d+\.(?:self_attn\.(?:q|k|v|o)_proj|mlp\.(?:gate|up|down)_proj)" if a.targets == "all"
           else r"model\.layers\.\d+\.self_attn\.(?:q|k|v|o)_proj")
    targets = [n for n, m in base.named_modules() if re.fullmatch(pat, n)]
    base.eval()
    if a.gate_context:  # a small local gate: rows cut to that many tokens (whole trajectories are 15-22k)
        def short(e):
            spans = [sp for sp in e["spans"] if sp[1] <= a.gate_context]
            return dict(e, ids=e["ids"][:spans[-1][1]], spans=spans) if spans and len(e["ids"]) > a.gate_context else e
        train, val = [short(e) for e in train], [short(e) for e in val]
    with torch.no_grad():
        probe = [e for e in (val + train) if e["tier"] == "native"][:6] or (val + train)[:6]
        base_nll = [nll(base, e["ids"], e["spans"]) for e in probe]
    emit("base_probe", nll=[round(x, 3) for x in base_nll], modules=len(targets))
    assert max(base_nll) < 5.0, "the base does not predict Gemma turns: the checkpoint was loaded wrongly"
    base.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    base.enable_input_require_grads()
    model = get_peft_model(base, LoraConfig(r=a.rank, lora_alpha=a.alpha, lora_dropout=a.dropout, bias="none",
                                            task_type="CAUSAL_LM", target_modules=targets))
    params = [p for n, p in model.named_parameters() if p.requires_grad]
    assert all("lora_" in n for n, p in model.named_parameters() if p.requires_grad)
    opt = torch.optim.AdamW(params, lr=a.lr, weight_decay=0.0)
    emit("lora", rank=a.rank, alpha=a.alpha, scale=a.alpha / a.rank, trainable=sum(p.numel() for p in params), modules=len(targets))
    lead = a.rank_id == 0
    if a.init_adapter:
        state = {n.replace("base_model.model.model.language_model.layers.", "base_model.model.model.layers."): v
                 for n, v in load_file(a.init_adapter / "adapter_model.safetensors").items()}
        old = json.loads((a.init_adapter / "adapter_config.json").read_text())
        assert old["r"] == a.rank and len(state) == len(params), (old["r"], len(state), len(params))
        set_peft_model_state_dict(model, state, adapter_name="default")
        emit("init_adapter", path=str(a.init_adapter), tensors=len(state),
             norm=round(float(sum(p.data.double().pow(2).sum().cpu() for p in params)) ** 0.5, 3))
    if a.world > 1:
        import datetime
        import torch.distributed as dist
        dist.init_process_group("gloo", init_method=f"tcp://127.0.0.1:{a.port}", rank=a.rank_id, world_size=a.world,
                                timeout=datetime.timedelta(hours=3))
        sync(params, what="weights")  # every process starts from process 0's adapter
        emit("world", rank=a.rank_id, of=a.world)

    def same_everywhere():
        """--world > 1: largest difference between the processes' adapter checksums (should be 0)."""
        if a.world == 1:
            return 0.0
        c = float(sum(p.data.double().abs().sum().cpu() for p in params))
        t = torch.tensor([c, -c], dtype=torch.float64)
        dist.all_reduce(t, op=dist.ReduceOp.MAX)
        return float(t[0] + t[1])

    val_tok = {}  # update -> per-row list of per-target-token NLL
    val_log = {}  # update -> per-row NLL, written with the rows so the served model can be asked about the same rows

    def validate(update=None):
        model.eval()
        with torch.no_grad():
            toks = [nll_tokens(base, e["ids"], e["spans"]) for e in val]
            rows = [(sum(t) / len(t), n_targets(e), e["tier"]) for t, e in zip(toks, val)]
        model.train()
        if update is not None and lead:
            val_log[update] = [round(x, 5) for x, _, _ in rows]
            val_tok[update] = [[round(v, 4) for v in t] for t in toks]
            a.out.mkdir(parents=True, exist_ok=True)
            with open(a.out / "val_rows.jsonl", "w") as f:
                for i, e in enumerate(val):
                    f.write(json.dumps({"ids": e["ids"], "spans": e["spans"], "nll": {str(u): v[i] for u, v in val_log.items()},
                                        "tok_nll": {str(u): v[i] for u, v in val_tok.items()}}) + "\n")
        out = {"all": sum(x * n for x, n, _ in rows) / max(1, sum(n for _, n, _ in rows))}
        for t in sorted({t for _, _, t in rows}):
            out[t] = sum(x * n for x, n, tt in rows if tt == t) / max(1, sum(n for _, n, tt in rows if tt == t))
        return {k: round(v, 4) for k, v in out.items()}

    model.train()
    if a.mode == "gate":
        longest = max((e for e in train if not a.gate_context or len(e["ids"]) <= a.gate_context), key=lambda e: len(e["ids"]))
        for step in range(2):
            tick = time.time(); opt.zero_grad(set_to_none=True)
            z = nll(base, longest["ids"], longest["spans"], True, a.world)
            sync(params)
            g = float(torch.nn.utils.clip_grad_norm_(params, 1.0)); opt.step()
            emit("gate_update", step=step + 1, loss=round(z, 4), grad=round(g, 4), tokens=len(longest["ids"]),
                 seconds_this=round(time.time() - tick, 1), peak_gb=mem_gb(True), spread=same_everywhere())
        if not lead:
            emit("gate_pass", rank=a.rank_id)
            return
        for n, p in model.named_parameters():
            if p.requires_grad:
                p.data.copy_(p.data.to(torch.bfloat16).to(p.dtype))
        model.eval()
        with torch.no_grad():
            ref = nll(base, train[0]["ids"], train[0]["spans"])
        saved = save_adapter(model, a.out / "gate-adapter")
        state = {n.replace("base_model.model.model.language_model.layers.", "base_model.model.model.layers."): v
                 for n, v in load_file(a.out / "gate-adapter" / "adapter_model.safetensors").items()}
        for n, p in model.named_parameters():
            if p.requires_grad:
                p.data.zero_()
        set_peft_model_state_dict(model, state, adapter_name="default")
        with torch.no_grad():
            again = nll(base, train[0]["ids"], train[0]["spans"])
        assert abs(ref - again) < 0.01, (ref, again)
        emit("gate_pass", adapter=saved, reload_delta=round(again - ref, 5))
        return

    n_updates = math.ceil(len(train) * a.epochs / a.accum)
    warmup = max(1, math.ceil(n_updates * 0.05))
    if lead:
        emit("val", update=0, nll=validate(0))
    order = list(range(len(train)))
    random.Random(a.seed).shuffle(order)
    order = order[a.skip_rows:] + order[:a.skip_rows]
    order = (order * math.ceil(a.epochs))[:n_updates * a.accum]
    done_tokens = 0
    for u in range(1, n_updates + 1):
        group = order[(u - 1) * a.accum:u * a.accum]
        lr = a.lr * (u / warmup if u <= warmup else 0.5 * (1 + math.cos(math.pi * (u - warmup) / max(1, n_updates - warmup))))
        for g in opt.param_groups:
            g["lr"] = lr
        opt.zero_grad(set_to_none=True); tick = time.time()
        zs = []
        for i in group[a.rank_id::a.world]:
            try:
                zs.append(nll(base, train[i]["ids"], train[i]["spans"], True, len(group)))
            except (torch.OutOfMemoryError, RuntimeError) as err:  # the row is skipped; what it had already added to the gradient stays
                if not isinstance(err, torch.OutOfMemoryError) and "out of memory" not in str(err):
                    raise
                MASK_CACHE.clear()
                torch.cuda.empty_cache() if DEV == "cuda" else torch.mps.empty_cache() if DEV == "mps" else None
                emit("oom_skip", update=u, row=train[i].get("issue"), tokens=len(train[i]["ids"]), peak_gb=mem_gb(True))
        if DEV != "cuda" and not all(math.isfinite(z) for z in zs):  # local run (f16): drop the whole update, keep going
            emit("nonfinite_skip", update=u, losses=[round(z, 4) if math.isfinite(z) else None for z in zs])
            opt.zero_grad(set_to_none=True)
            continue
        assert all(math.isfinite(z) for z in zs), zs
        out_of_time = bool(a.max_hours) and time.time() - START > a.max_hours * 3600
        stop = sync(params, stop=out_of_time)
        gn = float(torch.nn.utils.clip_grad_norm_(params, 1.0)); opt.step()
        toks = sum(len(train[i]["ids"]) for i in group); done_tokens += toks
        if u % 5 == 0 or u == 1:
            emit("update", update=u, of=n_updates, lr=round(lr, 7), loss=round(sum(zs) / max(1, len(zs)), 4), grad=round(gn, 3),
                 tok_per_s=round(toks / (time.time() - tick)), tokens_m=round(done_tokens / 1e6, 2),
                 peak_gb=mem_gb(True))
        if u % a.save_every == 0 or u == n_updates or stop:
            spread = same_everywhere()
            sync(params, what="weights")
            if lead:
                emit("val", update=u, nll=validate(u), spread=spread)
                emit("saved", update=u, **save_adapter(model, a.out / f"ckpt-{u:05d}"))
        if stop:
            emit("stopped_on_clock", update=u, of=n_updates)
            break
    emit("done", updates=u, hours=round((time.time() - START) / 3600, 2))


if __name__ == "__main__":
    try:
        main()
    except BaseException as e:  # noqa: BLE001
        import traceback
        emit("failure", type=type(e).__name__, error=str(e)[:500], traceback=traceback.format_exc()[-1500:])
        raise
