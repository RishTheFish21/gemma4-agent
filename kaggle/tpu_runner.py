# TPU job (Kaggle TPU v5e-8): train E4B LoRA variants with Tunix + qwix on the rows the GPU trainer uses
# ({"id","issue","repo","ids","spans"} per line), and write PEFT adapters vLLM loads like the GPU-trained ones.
# Built by tools/kaggle_tpu.py. The Tunix pipeline (dequantize the pack-quantized checkpoint, load it text-only on a
# (fsdp, tp) mesh, qwix LoRA on the attention einsums and MLP projections, chunked soft-capped loss, raw-to-PEFT layout)
# follows the public notebooks xiaoazuzong/g4-tpu-lora-train-e4b3 and g4-tpu-lora-export-e4b2.
#
# Output, same layout as the GPU notebook so tools/build_lora.py and the gate's probe work unchanged:
#   /kaggle/working/<run>/<tag>/out/ckpt-000NN/{adapter_model.safetensors, adapter_config.json}
#   /kaggle/working/<run>/<tag>/out/val_rows.jsonl   ids, spans, per-row and per-token NLL at update 0 and each checkpoint
#   /kaggle/working/<run>/<tag>/train_log.jsonl, /kaggle/working/<run>/summary.json
import base64, gc, glob, hashlib, json, math, os, random, re, subprocess, sys, time, traceback
from pathlib import Path

T0 = time.time()
RUN = json.loads(base64.b64decode("__RUN_JSON_B64__"))
WORK = Path("/kaggle/working") / RUN["run"]
WORK.mkdir(parents=True, exist_ok=True)
SUMMARY = {"run": {k: v for k, v in RUN.items() if k not in ("ref_shapes", "ref_config", "exclude_repos")}, "stages": {}, "variants": {}}
CHUNK = int(RUN.get("chunk", 256))
LCHUNK = int(RUN.get("loss_chunk", 512))
MAXT = int(RUN.get("max_targets", 4096))
MESH = tuple(RUN.get("mesh", [4, 2]))
FS = MESH[0]  # rows per update: the batch fills the fsdp axis
BUCKETS = sorted(RUN.get("buckets", [9216, 14336]))
assert all(b % CHUNK == 0 and min(b, MAXT) % LCHUNK == 0 for b in BUCKETS), BUCKETS


def log(*a):
    print(f"[{(time.time() - T0) / 60:6.1f}m]", *a, flush=True)


def save_summary():
    SUMMARY["minutes"] = round((time.time() - T0) / 60, 1)
    (WORK / "summary.json").write_text(json.dumps(SUMMARY, indent=1, default=str))


def stage(name, fn, *a, **k):
    t = time.time()
    log("=== stage", name)
    try:
        out = fn(*a, **k)
        SUMMARY["stages"][name] = {"ok": True, "sec": round(time.time() - t), **(out if isinstance(out, dict) else {})}
        return out
    except BaseException as e:
        SUMMARY["stages"][name] = {"ok": False, "sec": round(time.time() - t), "error": f"{type(e).__name__}: {e}"[:2000],
                                   "trace": traceback.format_exc()[-4000:]}
        raise
    finally:
        save_summary()


# ---------------------------------------------------------------- install
def install():
    logs = []

    def pip(*args, must=True):
        r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", *args], capture_output=True, text=True)
        logs.append({"cmd": " ".join(args)[-120:], "rc": r.returncode, "tail": (r.stdout + r.stderr)[-1200:]})
        assert r.returncode == 0 or not must, logs[-1]
        return r.returncode == 0

    pip(*RUN["pip"]["first"])
    for spec in RUN["pip"].get("pins", []):  # versions the public run trained with (later ones broke on jax 0.11)
        pip(spec)
    for spec in RUN["pip"].get("pins_no_deps", []):
        pip("--no-deps", spec)
    import importlib.metadata as md
    vers = {}
    for p in ("jax", "jaxlib", "libtpu", "flax", "qwix", "google-tunix", "optax", "numpy", "ml_dtypes", "safetensors"):
        try:
            vers[p] = md.version(p)
        except Exception:
            vers[p] = None
    import jax
    log("versions:", vers, "| devices:", len(jax.devices()), jax.devices()[0].device_kind)
    return {"versions": vers, "devices": len(jax.devices()), "device_kind": jax.devices()[0].device_kind, "pip": logs}


# ---------------------------------------------------------------- safetensors with numpy only
def st_header(path):
    with open(path, "rb") as f:
        n = int.from_bytes(f.read(8), "little")
        return json.loads(f.read(n)), 8 + n


def st_tensors(path):
    import numpy as np, ml_dtypes
    dt = {"BF16": ml_dtypes.bfloat16, "F16": np.float16, "F32": np.float32, "I32": np.int32, "I64": np.int64,
          "I8": np.int8, "U8": np.uint8, "BOOL": np.bool_}
    header, base = st_header(path)
    mm = np.memmap(path, dtype=np.uint8, mode="r")
    for k, v in header.items():
        if k == "__metadata__":
            continue
        a, b = v["data_offsets"]
        yield k, np.frombuffer(mm[base + a:base + b], dtype=dt[v["dtype"]]).reshape(v["shape"])


def st_write(path, tensors, metadata=None):
    import numpy as np, ml_dtypes
    name = {np.dtype(ml_dtypes.bfloat16): "BF16", np.dtype(np.float32): "F32", np.dtype(np.float16): "F16",
            np.dtype(np.int32): "I32", np.dtype(np.int64): "I64"}
    header, off = {}, 0
    if metadata:
        header["__metadata__"] = metadata
    for k, a in tensors.items():
        header[k] = {"dtype": name[a.dtype], "shape": list(a.shape), "data_offsets": [off, off + a.nbytes]}
        off += a.nbytes
    hb = json.dumps(header).encode()
    hb += b" " * ((8 - len(hb) % 8) % 8)
    with open(path, "wb") as f:
        f.write(len(hb).to_bytes(8, "little"))
        f.write(hb)
        for a in tensors.values():
            f.write(np.ascontiguousarray(a).tobytes())


# ---------------------------------------------------------------- the checkpoint, dequantized
DEQ = Path(RUN.get("deq_dir") or "/tmp/model_bf16")
ITEM = {"BF16": 2, "F16": 2, "F32": 4, "I32": 4, "I64": 8, "I8": 1, "U8": 1, "BOOL": 1}


def st_array(path, key, header=None, base=None):
    """One tensor of a safetensors file, memory-mapped."""
    import numpy as np, ml_dtypes
    dt = {"BF16": ml_dtypes.bfloat16, "F16": np.float16, "F32": np.float32, "I32": np.int32, "I64": np.int64,
          "I8": np.int8, "U8": np.uint8, "BOOL": np.bool_}
    if header is None:
        header, base = st_header(path)
    v = header[key]; a, b = v["data_offsets"]
    mm = np.memmap(path, dtype=np.uint8, mode="r")
    return np.frombuffer(mm[base + a:base + b], dtype=dt[v["dtype"]]).reshape(v["shape"])


def unpack(packed, scale, shape, group):
    """pack-quantized int4: [out, in/8] int32 words of 8 nibbles (offset 8) x per-group scales -> float32 [out, in]."""
    import numpy as np
    p = np.asarray(packed).astype(np.uint32)
    nib = np.stack([(p >> np.uint32(4 * i)) & np.uint32(0xF) for i in range(8)], axis=-1)
    q = (nib.reshape(p.shape[0], -1)[:, :shape[1]].astype(np.int16) - 8).astype(np.int8)   # [-8, 7]
    s = np.asarray(scale).astype(np.float32)                                              # [out, in/group]
    return (q.reshape(shape[0], -1, group).astype(np.float32) * s[:, :, None]).reshape(shape)


def dequantize(limit=None, model_dir=None):
    """compressed-tensors pack-quantized int4 -> bf16 safetensors: the grid values the scorer's vLLM computes with.
    One tensor is in memory at a time (the 31B does not fit otherwise); the checkpoint may be split over several files."""
    import numpy as np, ml_dtypes
    marker = DEQ / "done.json"
    if model_dir is None and marker.exists() and json.loads(marker.read_text()).get("model") == RUN["model"]:
        log("dequantize: reusing", DEQ)
        return dict(json.loads(marker.read_text()), reused=True)
    mdir = Path(model_dir) if model_dir else next(
        Path(p).parent for p in sorted(glob.glob(f"/kaggle/input/**/{RUN['model']}/**/config.json", recursive=True)))
    conf = json.loads((mdir / "config.json").read_text())
    qcfg = conf["quantization_config"]["config_groups"]["group_0"]["weights"]
    bits, group = int(qcfg["num_bits"]), int(qcfg["group_size"])
    assert bits == 4, qcfg
    skip = ("vision_tower", "audio_tower", "embed_vision", "embed_audio", "multi_modal_projector")
    where = {}  # tensor name -> (file, header, base)
    for f in sorted(mdir.glob("*.safetensors")):
        header, base = st_header(f)
        for k in header:
            if k != "__metadata__":
                where[k] = (f, header, base)

    def arr(k):
        f, header, base = where[k]
        return st_array(f, k, header, base)

    plain, packed = [], {}
    for k in where:
        if any(sk in k for sk in skip):
            continue
        mod, leaf = k.rsplit(".", 1)
        if leaf in ("weight_packed", "weight_scale", "weight_shape"):
            packed.setdefault(mod, set()).add(leaf)
        elif leaf not in ("weight_zero_point", "weight_g_idx", "input_scale"):
            plain.append(k)
    plan = {}  # output name -> (dtype name, shape, producer)
    for mod, leaves in packed.items():
        assert leaves == {"weight_packed", "weight_scale", "weight_shape"}, (mod, leaves)
        shape = [int(x) for x in arr(mod + ".weight_shape").tolist()]
        plan[mod + ".weight"] = ("BF16", shape, lambda mod=mod, shape=shape: unpack(
            arr(mod + ".weight_packed"), arr(mod + ".weight_scale"), shape, group).astype(ml_dtypes.bfloat16))
    for k in plain:
        f, header, _ = where[k]
        src_dt = header[k]["dtype"]
        if src_dt in ("F32", "F16", "BF16"):
            plan[k] = ("BF16", header[k]["shape"], lambda k=k: np.asarray(arr(k)).astype(ml_dtypes.bfloat16))
        else:
            plan[k] = (src_dt, header[k]["shape"], lambda k=k: np.asarray(arr(k)))
    # KV-shared layers (E2B/E4B) ship no k_proj / v_proj / k_norm, but Tunix builds them in every layer (unused there):
    # fill them from the last non-shared layer of the same attention type so the shapes match.
    tc = conf.get("text_config", conf)
    n_layers, n_shared = int(tc["num_hidden_layers"]), int(tc.get("num_kv_shared_layers") or 0)
    types, first_shared, filled = tc.get("layer_types") or [], n_layers - n_shared, 0
    for i in range(first_shared, n_layers) if n_shared else []:
        src = max(j for j in range(first_shared) if types[j] == types[i])
        for suffix in ("self_attn.k_proj.weight", "self_attn.v_proj.weight", "self_attn.k_norm.weight"):
            dk, sk = f"model.language_model.layers.{i}.{suffix}", f"model.language_model.layers.{src}.{suffix}"
            if dk not in plan and sk in plan:
                plan[dk] = plan[sk]; filled += 1
    names = list(plan)[:limit] if limit else list(plan)
    header, off = {}, 0
    for k in names:
        dt, shape, _ = plan[k]
        n = ITEM[dt] * int(np.prod(shape, dtype=np.int64)) if shape else ITEM[dt]
        header[k] = {"dtype": dt, "shape": list(shape), "data_offsets": [off, off + n]}
        off += n
    hb = json.dumps(header).encode()
    hb += b" " * ((8 - len(hb) % 8) % 8)
    DEQ.mkdir(parents=True, exist_ok=True)
    with open(DEQ / "model.safetensors", "wb") as f:
        f.write(len(hb).to_bytes(8, "little")); f.write(hb)
        for k in names:
            a = np.ascontiguousarray(plan[k][2]())
            assert a.nbytes == header[k]["data_offsets"][1] - header[k]["data_offsets"][0], (k, a.shape, a.dtype, header[k])
            f.write(a.tobytes())
    for fn in ("config.json", "tokenizer.json", "tokenizer_config.json", "chat_template.jinja", "generation_config.json"):
        if (mdir / fn).exists():
            (DEQ / fn).write_bytes((mdir / fn).read_bytes())
    cfg = json.loads((DEQ / "config.json").read_text())
    for holder in (cfg, cfg.get("text_config") or {}):
        holder.pop("quantization_config", None)
    (DEQ / "config.json").write_text(json.dumps(cfg, indent=1))
    out = {"model": RUN["model"], "model_dir": str(mdir), "files": len({str(v[0]) for v in where.values()}),
           "quantized_modules": len(packed), "plain_tensors": len(plain), "out_tensors": len(names), "bytes": off, "group": group,
           "kv_shared_filled": filled, "first_shared_layer": first_shared, "layers": n_layers}
    if model_dir is None:
        (DEQ / "done.json").write_text(json.dumps(out))
    return out


def system_report():
    import shutil
    out = {"ram_gb": round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1), "cpus": os.cpu_count()}
    for d in ("/tmp", "/dev/shm", "/kaggle/working"):
        try:
            out["free_gb " + d] = round(shutil.disk_usage(d).free / 2**30, 1)
        except Exception:
            out["free_gb " + d] = None
    log("system:", out)
    need = RUN.get("need") or {}
    assert out["ram_gb"] >= need.get("ram_gb", 0), f"needs {need.get('ram_gb')} GB of RAM, the machine has {out['ram_gb']}"
    if not (DEQ / "done.json").exists():
        free = out.get("free_gb " + str(DEQ.parent))
        assert free is None or free >= need.get("tmp_gb", 0), f"needs {need.get('tmp_gb')} GB free in {DEQ.parent}, has {free}"
    return out


def model_config():
    from tunix.models.gemma4 import config as cfg_lib
    name = RUN.get("preset") or next(p for key, p in (("e4b", "gemma4_e4b_it"), ("e2b", "gemma4_e2b_it"), ("31b", "gemma4_31b"),
                                                     ("12b", "gemma4_12b_it")) if key in RUN["model"].lower())
    return getattr(cfg_lib.ModelConfig, name)(), name


def load_model():
    import dataclasses
    import jax, jax.numpy as jnp
    from tunix.models.gemma4 import params_safetensors
    mc, _ = model_config()
    repl = {}
    # bf16 activations like the GPU trainer and vLLM; flash attention, or 14k x 14k score matrices per layer do not fit.
    # Gradient checkpointing (remat) stays off until qwix has created the LoRA params (it creates them on the first call).
    for k, v in (("dtype", jnp.bfloat16), ("param_dtype", jnp.bfloat16), ("use_flash_attention", True),
                 ("flash_attention_block_size", int(RUN.get("flash_block", 512)))):
        if hasattr(mc, k):
            repl[k] = v
    mc = dataclasses.replace(mc, **repl)
    mesh = jax.make_mesh(MESH, ("fsdp", "tp"), axis_types=(jax.sharding.AxisType.Auto,) * 2)
    # Tunix's loader reshapes and stacks every layer's q, k, v with jax.numpy before it shards anything, which builds
    # those arrays whole on chip 0. The E4B's fit there; the 31B's filled the chip (tz31a/tz31b, RESOURCE_EXHAUSTED on
    # HBM0 inside create_model_from_safe_tensors). With numpy in its place they stay on the host (same transpose /
    # reshape / stack calls) and each tensor goes from host memory straight to its 8 shards.
    import numpy as _np
    _jnp = params_safetensors.jnp
    params_safetensors.jnp = _np
    try:
        with mesh:
            model = params_safetensors.create_model_from_safe_tensors(str(DEQ), mc, mesh=mesh, dtype=jnp.bfloat16, text_only=True)
    finally:
        params_safetensors.jnp = _jnp
    return model, mesh


def hbm():
    import jax
    out = []
    for d in jax.local_devices():
        try:
            out.append(round(d.memory_stats().get("bytes_in_use", 0) / 2**30, 2))
        except Exception:
            out.append(None)
    return out


# ---------------------------------------------------------------- rows
def is_val(issue, frac):
    return int(hashlib.sha256(str(issue).encode()).hexdigest(), 16) % 10_000 < frac * 10_000


CH_OPEN, CH_CLOSE, CALL = 100, 101, 48           # <|channel>  <channel|>  <|tool_call>   (Gemma 4 tokenizer)
EDIT_CALLS = {8982, 5986}                         # third token after <|tool_call> for call:edit_file / call:write_file


def shape_spans(ids, spans, v):
    """Which tokens of a row are trained on. think=mask: a turn's thought (<|channel>thought ... <channel|>) stays in
    the context but is not a target, so the adapter is not taught the rows' short stock thoughts (k009: adapters trained
    on them answered every step with a one-line phrase and looped). phase=edit: only turns from the first edit_file /
    write_file call on are targets; navigation before it is context."""
    out = [list(x) for x in spans]
    if v.get("phase") == "edit":
        first = None
        for i, (a, b) in enumerate(out):
            seg = ids[a:b]
            if CALL in seg:
                j = seg.index(CALL)
                if len(seg) > j + 3 and seg[j + 3] in EDIT_CALLS:
                    first = i; break
        out = [] if first is None else out[first:]
    if v.get("think") == "mask":
        cut = []
        for a, b in out:
            seg = ids[a:b]
            if seg and seg[0] == CH_OPEN and CH_CLOSE in seg:
                a = a + seg.index(CH_CLOSE) + 1
            if b > a:
                cut.append([a, b])
        out = cut
    return out


def gather_rows(v):
    """Rows of the named files, in order. An issue that is in two files is taken from the first (by_id: every row,
    only exact duplicates of a row id are dropped). Rows of the excluded evaluation repositories are left out."""
    banned = set(RUN.get("exclude_repos") or [])
    seen, rows, n_banned, n_long, n_tier, n_empty = set(), [], 0, 0, 0, 0
    for name in v["rows"]:
        hits = sorted(glob.glob("/kaggle/input/**/" + name, recursive=True))
        assert hits, name + " is not in any attached input"
        for line in open(hits[0]):
            d = json.loads(line)
            key = d["id"] if v.get("by_id") else d["issue"]
            if key in seen:
                continue
            seen.add(key)
            if d.get("repo") in banned:
                n_banned += 1; continue
            if len(d["ids"]) > (int(v.get("max_len") or 0) or BUCKETS[-1]):
                n_long += 1; continue
            if v.get("tier") and d.get("tier") != v["tier"]:
                n_tier += 1; continue
            spans = shape_spans(d["ids"], d["spans"], v)
            if not spans:
                n_empty += 1; continue
            rows.append({"id": d.get("id"), "issue": d["issue"], "tier": d.get("tier"), "ids": d["ids"], "spans": spans})
        log(v["tag"], "rows:", hits[0], os.path.getsize(hits[0]), "bytes; kept so far", len(rows))
    val = [r for r in rows if is_val(r["issue"], v["val_frac"])]
    train = [r for r in rows if not is_val(r["issue"], v["val_frac"])]
    random.Random(v["seed"]).shuffle(val)
    val = val[:v["val_max"]]
    random.Random(v["seed"]).shuffle(train)
    return train, val, {"banned": n_banned, "too_long": n_long, "other_tier": n_tier, "no_targets": n_empty}


def bucket_of(n, cap=None):
    for b in BUCKETS:
        if n <= b and (cap is None or b <= cap):
            return b
    return None


def batchify(rows, L):
    """[B, L] tokens, input mask, and target mask where tgt[b, t] means: position t predicts a target token (t + 1)."""
    import numpy as np
    B = len(rows)
    tok = np.zeros((B, L), np.int32); inp = np.zeros((B, L), np.bool_); tgt = np.zeros((B, L), np.bool_)
    for b, r in enumerate(rows):
        if r is None:  # filler: no inputs to attend except one token, no targets
            inp[b, 0] = True
            continue
        n = len(r["ids"])
        tok[b, :n] = r["ids"]; inp[b, :n] = True
        for s, e in r["spans"]:
            tgt[b, s - 1:e - 1] = True
    return tok, inp, tgt


def make_fns():
    import jax, jax.numpy as jnp
    from tunix.sft import utils as sft_utils

    def token_ll(model, tok, inp):
        """[B, L]: log-probability of tok[t + 1] given tok[: t + 1] (soft-capped logits, float32)."""
        positions = sft_utils.build_positions_from_mask(inp)
        attn = sft_utils.make_causal_attn_mask(inp)
        h, _ = model(tok, positions, None, attn, skip_lm_head=True)          # [B, L, D] after the final norm
        nxt = jnp.roll(tok, -1, axis=1)
        B, L, D = h.shape
        hs = h.reshape(B, L // CHUNK, CHUNK, D).transpose(1, 0, 2, 3)
        ns = nxt.reshape(B, L // CHUNK, CHUNK).transpose(1, 0, 2)

        @jax.checkpoint
        def one(carry, xs):
            hh, nn = xs
            lp = jax.nn.log_softmax(model.compute_final_logits(hh), axis=-1)
            return carry, jnp.take_along_axis(lp, nn[..., None], axis=-1)[..., 0]

        _, ll = jax.lax.scan(one, jnp.float32(0), (hs, ns))                  # [L / CHUNK, B, CHUNK]
        return ll.transpose(1, 0, 2).reshape(B, L).astype(jnp.float32)

    def loss_fn(model, tok, inp, tgt, real):
        """Mean over the real rows of each row's mean NLL over its target tokens. Logits are computed only at the target
        positions (at most MAXT a row, 512 at a time, each chunk rematerialised in the backward pass), as a public 31B
        TPU trainer does: full-length logits are L x 262k float32."""
        positions = sft_utils.build_positions_from_mask(inp)
        attn = sft_utils.make_causal_attn_mask(inp)
        h, _ = model(tok, positions, None, attn, skip_lm_head=True)
        B, L, D = h.shape
        MT = min(L, MAXT)
        order = jnp.argsort(jnp.logical_not(tgt), axis=1, stable=True)[:, :MT]      # target positions first
        w = jnp.take_along_axis(tgt, order, axis=1).astype(jnp.float32)
        hs = jnp.take_along_axis(h, order[..., None], axis=1)
        ns = jnp.take_along_axis(jnp.roll(tok, -1, axis=1), order, axis=1)
        n = MT // LCHUNK

        @jax.checkpoint
        def one(args):
            hc, nc, wc = args
            logits = model.compute_final_logits(hc)
            lse = jax.nn.logsumexp(logits, axis=-1)
            gold = jnp.take_along_axis(logits, nc[..., None], axis=-1)[..., 0]
            return ((lse - gold) * wc).sum(axis=1)

        parts = jax.lax.map(one, (hs.reshape(B, n, LCHUNK, D).swapaxes(0, 1), ns.reshape(B, n, LCHUNK).swapaxes(0, 1),
                                  w.reshape(B, n, LCHUNK).swapaxes(0, 1)))               # [n, B]
        per_row = parts.sum(axis=0) / jnp.maximum(w.sum(axis=1), 1.0)
        return (per_row * real).sum() / jnp.maximum(real.sum(), 1.0)

    return token_ll, loss_fn


# ---------------------------------------------------------------- export
PAT = re.compile(r"^layers/(\d+)/(attn|mlp)/(q_einsum|kv_einsum|attn_vec_einsum|gate_proj|up_proj|down_proj)/(w|kernel)_lora_([ab])$")


def to_peft(raw, rank):
    """qwix splits each einsum weight into a = contracting dims x r and b = r x the remaining dims:
      q_einsum        w [N,D,H]   a [D,r]    b [r,N,H]   -> q_proj  A = a.T        B = b->[r,N*H].T
      kv_einsum       w [2,K,D,H] a [D,r]    b [r,2,K,H] -> k_proj / v_proj share A; B = b[:,0|1]->[r,K*H].T
      attn_vec_einsum w [N,H,D]   a [N,H,r]  b [r,D]     -> o_proj  A = a->[N*H,r].T  B = b.T
      mlp *_proj      kernel [in,out] a [in,r] b [r,out]  -> A = a.T, B = b.T
    The scale alpha / r is the same in both frameworks."""
    import numpy as np, ml_dtypes
    pairs = {}
    for k, v in raw.items():
        m = PAT.match(k)
        assert m, "unexpected LoRA tensor: " + k
        pairs.setdefault((int(m.group(1)), m.group(3)), {})[m.group(5)] = np.asarray(v, np.float32)
    out = {}

    def put(layer, proj, A, B):
        part = "self_attn" if proj in ("q_proj", "k_proj", "v_proj", "o_proj") else "mlp"
        key = f"base_model.model.model.language_model.layers.{layer}.{part}.{proj}"
        assert A.shape[0] == rank and B.shape[1] == rank, (key, A.shape, B.shape)
        out[key + ".lora_A.weight"] = np.ascontiguousarray(A).astype(ml_dtypes.bfloat16)
        out[key + ".lora_B.weight"] = np.ascontiguousarray(B).astype(ml_dtypes.bfloat16)

    for (layer, mod), ab in sorted(pairs.items()):
        a, b = ab["a"], ab["b"]
        if mod == "q_einsum":
            put(layer, "q_proj", a.T, b.reshape(rank, -1).T)
        elif mod == "kv_einsum":
            assert b.shape[1] == 2, b.shape
            put(layer, "k_proj", a.T, b[:, 0].reshape(rank, -1).T)
            put(layer, "v_proj", a.T, b[:, 1].reshape(rank, -1).T)
        elif mod == "attn_vec_einsum":
            put(layer, "o_proj", a.reshape(-1, rank).T, b.T)
        else:
            put(layer, mod, a.T, b.T)
    return out


def check_against_reference(peft, rank, partial=False):
    """Same tensor names and shapes as an adapter of the GPU trainer that vLLM has served (rank 16 there)."""
    if partial or not RUN.get("ref_shapes"):  # no GPU-trained adapter of this model to compare with: structure only
        assert peft and all(k.startswith("base_model.model.model.language_model.layers.") for k in peft)
        assert all((a.shape[0] if ".lora_A." in k else a.shape[1]) == rank for k, a in peft.items())
        return
    ref = RUN["ref_shapes"]; ref_rank = int(RUN["ref_rank"])
    want = {k: [rank if (d == ref_rank and ((".lora_A." in k and i == 0) or (".lora_B." in k and i == 1))) else d
                for i, d in enumerate(s)] for k, s in ref.items()}
    extra = sorted(set(peft) - set(want)); missing = sorted(set(want) - set(peft))
    wrong = [k for k in want if k in peft and list(peft[k].shape) != want[k]]
    assert not extra and not missing and not wrong, {"extra": extra[:4], "missing": missing[:4], "wrong": wrong[:4]}


def raw_lora(lm):
    import numpy as np, jax
    from flax import nnx
    raw = {}
    for path, val in nnx.iter_graph(lm):
        if isinstance(val, nnx.LoRAParam):
            raw["/".join(map(str, path))] = np.asarray(jax.device_get(val.value)).astype(np.float32)
    return raw


def save_adapter(lm, path, v, update):
    import numpy as np
    peft = to_peft(raw_lora(lm), int(v["rank"]))
    check_against_reference(peft, int(v["rank"]), partial=bool(v.get("modules")))
    path.mkdir(parents=True, exist_ok=True)
    st_write(path / "adapter_model.safetensors", peft, metadata={"format": "pt"})
    alpha = float(v["alpha"])
    cfg = dict(RUN["ref_config"], r=int(v["rank"]), lora_alpha=int(alpha) if alpha == int(alpha) else alpha,
               lora_dropout=0.0, inference_mode=True)
    if v.get("modules"):  # name only what the file holds
        cfg["target_modules"] = sorted({k.split(".")[-3] for k in peft})
        cfg["layers_to_transform"] = sorted({int(k.split(".layers.")[1].split(".")[0]) for k in peft})
    (path / "adapter_config.json").write_text(json.dumps(cfg, indent=2) + "\n")
    sha = hashlib.sha256((path / "adapter_model.safetensors").read_bytes()).hexdigest()
    b_norm = float(sum(float(np.square(a.astype(np.float32)).sum()) for k, a in peft.items() if ".lora_B." in k)) ** 0.5
    return {"path": str(path), "tensors": len(peft), "bytes": (path / "adapter_model.safetensors").stat().st_size,
            "sha256": sha[:16], "lora_b_norm": round(b_norm, 4), "update": update}


# ---------------------------------------------------------------- one variant
def run_variant(v):
    import numpy as np, optax, jax, jax.numpy as jnp, qwix
    from flax import nnx
    tag = v["tag"]; out = WORK / tag / "out"; out.mkdir(parents=True, exist_ok=True)
    info = SUMMARY["variants"].setdefault(tag, {"cfg": v})
    t_start = time.time()
    train, val, dropped = gather_rows(v)
    info["data"] = {"train": len(train), "val": len(val), **dropped, "train_tokens": sum(len(r["ids"]) for r in train),
                    "target_tokens": sum(e - s for r in train for s, e in r["spans"]),
                    "longest": max(len(r["ids"]) for r in train)}
    log(tag, "data:", info["data"]); save_summary()
    model, mesh = load_model()
    token_ll, loss_fn = make_fns()
    val_row, val_tok, val_skip = {}, {}, set()

    def make_ev():  # one compiled evaluator per model object, so the base model's programs can be dropped with it
        @nnx.jit
        def ev(mm, tok, inp):
            return token_ll(mm, tok, inp)
        return ev

    def validate(m, update, ev):
        """Per-token NLL of every validation row; rows go FS at a time, padded to the bucket of the longest."""
        rows_nll = []
        with mesh:
            for i in range(0, len(val), FS):
                grp = val[i:i + FS]
                L = bucket_of(max(len(r["ids"]) for r in grp))
                tok, inp, _ = batchify(grp + [None] * (FS - len(grp)), L)
                if i in val_skip:  # this group's bucket did not fit earlier: it stays out of every validation
                    rows_nll.extend([] for _ in grp)
                    continue
                try:
                    ll = np.asarray(jax.device_get(ev(m, tok, inp)))
                except Exception as e:  # a validation bucket that does not fit must not cost the variant
                    if "RESOURCE_EXHAUSTED" not in str(e):
                        raise
                    val_skip.add(i)
                    log(tag, "validation rows", i, "to", i + len(grp) - 1, "skipped: RESOURCE_EXHAUSTED at bucket", L)
                    jax.clear_caches(); gc.collect()
                    rows_nll.extend([] for _ in grp)
                    continue
                for b, r in enumerate(grp):
                    rows_nll.append([round(float(-ll[b, t - 1]), 4) for s, e in r["spans"] for t in range(s, e)])
        val_tok[str(update)] = rows_nll
        val_row[str(update)] = [round(sum(t) / len(t), 5) if t else None for t in rows_nll]
        with open(out / "val_rows.jsonl", "w") as f:
            for i, r in enumerate(val):
                f.write(json.dumps({"id": r["id"], "ids": r["ids"], "spans": r["spans"],
                                    "nll": {u: x[i] for u, x in val_row.items()},
                                    "tok_nll": {u: x[i] for u, x in val_tok.items()}}) + "\n")
        n = sum(len(t) for t in rows_nll)
        return round(sum(sum(t) for t in rows_nll) / max(1, n), 4)

    if val:
        t = time.time()
        ev0 = make_ev()
        info["val"] = {"0": validate(model, 0, ev0)}
        del ev0
        log(tag, "val at 0:", info["val"]["0"], f"({time.time() - t:.0f} s)", "hbm", hbm()); save_summary()

    # v["modules"]: a regex over qwix module paths (layers/<n>/attn/q_einsum ...) to adapt fewer modules: every adapted
    # module costs serving time (a public report has a 300-module adapter slowing the 31B by 35% on the scorer).
    provider = qwix.LoraProvider(
        module_path=v.get("modules") or r".*(q_einsum|kv_einsum|qkv_einsum|attn_vec_einsum|gate_proj|up_proj|down_proj).*",
        rank=int(v["rank"]), alpha=float(v["alpha"]))
    dummy = {"tokens": jnp.ones((FS, 2), jnp.int32), "positions": jnp.ones((FS, 2), jnp.int32)}
    for k, x in model.get_model_input().items():
        if k not in dummy and hasattr(x, "shape") and x.ndim >= 1:
            dummy[k] = jnp.ones((FS,) + tuple(x.shape[1:]), x.dtype)
    with mesh:
        lm = qwix.apply_lora_to_model(model, provider, rngs=nnx.Rngs(int(v["seed"])), **dummy)
    import dataclasses
    from tunix.models.gemma4 import config as cfg_lib
    n_cfg = 0
    for _, m in (lm.iter_modules() if hasattr(lm, "iter_modules") else nnx.iter_modules(lm)):
        c = getattr(m, "config", None)
        if c is not None and hasattr(c, "remat_config"):
            m.config = dataclasses.replace(c, remat_config=getattr(cfg_lib.RematConfig, str(RUN.get("remat", "DECODER")))); n_cfg += 1
    n_lora = sum(1 for _, x in nnx.iter_graph(lm) if isinstance(x, nnx.LoRAParam))
    assert n_lora, "qwix created no LoRA params"
    # fp32 master weights for the adapter, bf16 where the forward pass reads them (after a public 31B TPU trainer): qwix
    # creates lora_a / lora_b in bf16, where Adam's lr-sized steps are below half an ulp for most lora_a entries.
    master = "bf16"
    if int(RUN.get("master_fp32", 1)):
        try:
            from qwix._src.providers import lora as _ql
            if not getattr(_ql, "_g4_cast", False):
                _orig = _ql._get_or_create_lora_params

                def _cast(*a, **kw):
                    x, y = _orig(*a, **kw)
                    return x.astype(jnp.bfloat16), y.astype(jnp.bfloat16)
                _ql._get_or_create_lora_params = _cast
                _ql._g4_cast = True
            for _, x in nnx.iter_graph(lm):
                if isinstance(x, nnx.LoRAParam) and x.value.dtype != jnp.float32:
                    x.value = x.value.astype(jnp.float32)
            master = "fp32"
        except Exception as e:
            log(tag, "fp32 master weights not applied:", repr(e)[:200])
    info["lora"] = {"params": n_lora, "master": master, "remat": str(RUN.get("remat", "DECODER")), "remat_modules": n_cfg, "rank": v["rank"], "alpha": v["alpha"]}
    del model
    jax.clear_caches(); gc.collect()
    ev_lm = make_ev()

    n_updates = math.ceil(len(train) * v["epochs"] / FS)
    if v.get("max_updates"):
        n_updates = min(n_updates, int(v["max_updates"]))
    warmup = max(1, math.ceil(n_updates * 0.05))
    order = (list(range(len(train))) * math.ceil(v["epochs"]))[:n_updates * FS]

    def lr_at(count):  # count = updates already applied; the GPU trainer's schedule with u = count + 1
        u = count + 1
        return v["lr"] * jnp.where(u <= warmup, u / warmup,
                                   0.5 * (1 + jnp.cos(jnp.pi * (u - warmup) / max(1, n_updates - warmup))))

    opt = nnx.Optimizer(lm, optax.chain(optax.clip_by_global_norm(1.0), optax.adamw(lr_at, weight_decay=0.0)), wrt=nnx.LoRAParam)

    # donation: without it the step keeps a second copy of every base weight for its outputs (tz31h: ~6 GB fixed
    # surplus per chip, RESOURCE_EXHAUSTED at every length); the public trainer donates model and optimizer too
    @nnx.jit(**({"donate_argnums": (0, 1)} if int(RUN.get("donate", 1)) else {}))
    def step(model, opt, tok, inp, tgt, real):
        def f(m):
            return loss_fn(m, tok, inp, tgt, real)
        loss, grads = nnx.value_and_grad(f, argnums=nnx.DiffState(0, nnx.LoRAParam))(model)
        try:                       # flax >= 0.11: update(model, grads); older: update(grads)
            opt.update(model, grads)
        except TypeError:
            opt.update(grads)
        return loss

    info["plan"] = {"updates": n_updates, "warmup": warmup, "rows_per_update": FS}
    log(tag, "lora:", info["lora"], "| plan:", info["plan"], "hbm", hbm()); save_summary()
    logf = open(WORK / tag / "train_log.jsonl", "w")
    cap, skipped, done_tokens, u_done, stop = None, 0, 0, 0, False
    t_end = t_start + float(v.get("max_minutes", 600)) * 60
    info["checkpoints"] = []
    with mesh:
        for u in range(1, n_updates + 1):
            grp = [train[i] for i in order[(u - 1) * FS:u * FS]]
            if cap:
                skipped += sum(len(r["ids"]) > cap for r in grp)
                grp = [r for r in grp if len(r["ids"]) <= cap]
            if not grp:
                continue
            L = bucket_of(max(len(r["ids"]) for r in grp), cap)
            real = np.asarray([1.0] * len(grp) + [0.0] * (FS - len(grp)), np.float32)
            tok, inp, tgt = batchify(grp + [None] * (FS - len(grp)), L)
            t = time.time()
            try:
                loss = float(step(lm, opt, tok, inp, tgt, real))
            except Exception as e:  # the longest bucket does not fit: go on without the rows that need it
                info.setdefault("oom_all", []).append({"update": u, "bucket": L, "error": str(e)[:200]}); save_summary()
                if "RESOURCE_EXHAUSTED" not in str(e) or L == BUCKETS[0]:
                    raise
                cap = max(b for b in BUCKETS if b < L)
                info["oom"] = {"update": u, "bucket": L, "new_cap": cap, "error": str(e)[:300]}
                log(tag, "RESOURCE_EXHAUSTED at bucket", L, "-> rows longer than", cap, "are skipped from here on")
                jax.clear_caches(); gc.collect()
                continue
            assert math.isfinite(loss), loss
            toks = sum(len(r["ids"]) for r in grp); done_tokens += toks; u_done = u
            rec = {"update": u, "of": n_updates, "bucket": L, "rows": len(grp), "loss": round(loss, 4),
                   "sec": round(time.time() - t, 2), "tok_per_s": round(toks / max(1e-6, time.time() - t)),
                   "tokens_m": round(done_tokens / 1e6, 3)}
            logf.write(json.dumps(rec) + "\n"); logf.flush()
            if u <= 3 or u % 10 == 0:
                log(tag, rec)
            stop = time.time() > t_end or (time.time() - T0) / 60 > float(RUN.get("minutes", 660))
            if u % int(v["save_every"]) == 0 or u == n_updates or stop:
                ck = save_adapter(lm, out / f"ckpt-{u:05d}", v, u)
                if val:
                    info["val"][str(u)] = validate(lm, u, ev_lm)
                    ck["val"] = info["val"][str(u)]
                info["checkpoints"].append(ck)
                log(tag, "saved:", ck); save_summary()
            if stop:
                log(tag, "stopped on the clock at update", u, "of", n_updates)
                break
    logf.close()
    info.update(updates=u_done, skipped_long_rows=skipped, tokens=done_tokens, minutes=round((time.time() - t_start) / 60, 1),
                hbm=hbm())
    save_summary()
    del lm, opt
    jax.clear_caches(); gc.collect()
    return True


if __name__ == "__main__":
    try:
        stage("system", system_report)
        stage("install", install)
        stage("dequantize", dequantize)
        for v in RUN["variants"]:
            if (time.time() - T0) / 60 > float(RUN.get("minutes", 660)):
                log(v["tag"], "skipped: the job's time is up"); SUMMARY["variants"][v["tag"]] = {"skipped": "time"}
                continue
            if v.get("only_before") and (time.time() - T0) / 60 > float(v["only_before"]):  # a fallback for an earlier variant that failed
                log(v["tag"], "skipped: fallback not needed"); SUMMARY["variants"][v["tag"]] = {"skipped": "fallback"}
                continue
            try:
                stage("variant_" + v["tag"], run_variant, v)
            except Exception as e:  # one variant failing does not stop the others
                log(v["tag"], "FAILED:", type(e).__name__, str(e)[:600])
                import jax
                jax.clear_caches(); gc.collect()
    except BaseException as e:
        log("stopped:", type(e).__name__, str(e)[:800])
    finally:
        save_summary()
        log("done:", {k: {kk: vv for kk, vv in s.items() if kk not in ("trace", "pip")} for k, s in SUMMARY["stages"].items()})
