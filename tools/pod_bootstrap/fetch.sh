#!/bin/bash
# Runs ON the pod. Mirrors the Kaggle input layout under /kaggle/input. Each step is skipped once its marker exists.
# Needs the Kaggle token in /root/.kaggle/access_token (the user copies it; nothing here reads or prints it).
K=/root/g4/kcli/bin/kaggle
I=/kaggle/input
L=/root/g4/logs; mkdir -p $L
step() { name=$1; shift; [ -e $L/$name.done ] && return; echo "$(date -u +%H:%M:%S) start $name"; if "$@" > $L/$name.log 2>&1; then touch $L/$name.done; echo "$(date -u +%H:%M:%S) done $name"; else echo "$(date -u +%H:%M:%S) FAILED $name"; fi; }
wheelhouse() { d=$I/datasets/metric/gemma-4-developer-agent-wheelhouse; mkdir -p $d && $K datasets download metric/gemma-4-developer-agent-wheelhouse -p $d --unzip -q; }
scorer_env() { d=$I/notebooks/rishadsy/g4-scorer-env; mkdir -p $d && $K kernels output rishadsy/g4-scorer-env -p $d -q; }
model() { d=$I/models/google/gemma-4/Other/$1/2; mkdir -p $d && $K models instances versions download google/gemma-4/Other/$1/2 -p $d --untar -q; }
comp() { d=$I/competitions/gemma-4-developer-agent; mkdir -p $d && $K competitions download gemma-4-developer-agent -p $d -q && cd $d && unzip -q -o gemma-4-developer-agent.zip && rm gemma-4-developer-agent.zip; }
fresh() { d=$I/datasets/moshegolderson/freshswe-py; mkdir -p $d && $K datasets download moshegolderson/freshswe-py -p $d --unzip -q; }
ood45() { d=$I/datasets/rodrigospalma/ood45-bugfix-split; mkdir -p $d && $K datasets download rodrigospalma/ood45-bugfix-split -p $d --unzip -q; }
kit() { d=$I/datasets/dmitriigluzdov/gemma-4-serving-and-lora-verification-kit; mkdir -p $d && $K datasets download dmitriigluzdov/gemma-4-serving-and-lora-verification-kit -p $d --unzip -q; }
step wheelhouse wheelhouse &
step scorer_env scorer_env &
step model31b model gemma-4-31b-it-qat-w4a16-ct &
step modele4b model gemma-4-e4b-it-qat-w4a16-ct &
step comp comp &
step fresh fresh &
step ood45 ood45 &
step kit kit &
wait
echo "$(date -u +%H:%M:%S) all steps finished"
