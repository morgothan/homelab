#!/bin/bash
# prep-build.sh (run ON spark1, as nat): build the TensorFold native engine for GB10 and stage it in $BASE/engine-bin,
# then copy engine-bin to spark2. No GPU is attached to the build container; it is memory-capped so it can run
# while vLLM is serving. Source: bertholomus/TensorFold branch deepseek-v41-zig @3ff3b2a + patches/000{1,2,3}.
set -euo pipefail
B=/home/nat/tf1017
IMAGE=nvcr.io/nvidia/pytorch:26.07-py3
cd $B
[ -d zig-aarch64-linux-0.17.0 ] || { curl -sSL -o zig.tar.xz https://ziglang.org/download/0.17.0/zig-aarch64-linux-0.17.0.tar.xz \
  && echo "9e8d11661d4ae3bd57702a3832781e23ad151dde5798e16a5ccd503f65234ff8  zig.tar.xz" | sha256sum -c - && tar xf zig.tar.xz && rm zig.tar.xz; }
if [ ! -d engine ]; then
  git clone -q -b deepseek-v41-zig https://github.com/bertholomus/TensorFold.git engine
  (cd engine && git checkout -q 3ff3b2a && git checkout -q -B tp2-lane && git -c user.name=tf -c user.email=tf@local am -q ../patches/*.patch)
fi
git -C engine log --oneline -4
docker run --rm --name tf1017-build --network host --memory 10g --user "$(id -u):$(id -g)" -v $B:/work $IMAGE bash -c '
  set -e; export PATH=/work/zig-aarch64-linux-0.17.0:$PATH ZIG_GLOBAL_CACHE_DIR=/work/zigcache HOME=/work/home
  mkdir -p $HOME $ZIG_GLOBAL_CACHE_DIR; cd /work/engine; zig version
  zig build install native -Dtarget=aarch64-linux-gnu.2.28 -Doptimize=ReleaseFast -Dnvcc=/usr/local/cuda/bin/nvcc -Dsm=121 2>&1 | tail -40
  exit ${PIPESTATUS[0]}'
mkdir -p engine-bin
cp -a engine/zig-out/bin/. engine/zig-out/native/bin/. engine-bin/ 2>/dev/null || cp -a engine/zig-out/bin/. engine-bin/
cp -a engine/tools/dsv41-zig/inputs/node_inputs.sh engine/tools/dsv41-zig/inputs/make_token_map.py engine-bin/
ls -la engine-bin | grep -E "tensorfold-native|tf-dsv41-lanes|tf-dsv41-rank-cache|node_inputs" || { echo "expected binaries missing" >&2; exit 1; }
rsync -a --delete engine-bin/ nat@spark2.${LOCAL}:$B/engine-bin/
echo BUILD_DONE
