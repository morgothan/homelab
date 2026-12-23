#!/bin/bash
# build074.sh (run ON spark1): engine for kit v0.7.4 = upstream 347fdcb + our GID patch (the seed/top_k patch is upstream now).
# Builds into v073/engine-bin-v074 and copies it to spark2; the v0.7.3 engine-bin is untouched (rollback).
set -euo pipefail
B=/home/nat/tf1017; V=$B/v073; OUT=$V/engine-bin-v074
IMAGE=nvcr.io/nvidia/pytorch:26.07-py3
cd $V/engine
git fetch -q origin
git checkout -q -B tp2-v074 347fdcbd1703bf3ce487428ed94f143d6d1913d6
git -c user.name=tf -c user.email=tf@local cherry-pick c2abd0e7   # dsv41: served ring reads TF_RDMA_GID_INDEX
grep -q servedGidIndex zig/src/families/dsv41/model.zig || { echo "GID patch missing" >&2; exit 1; }
git log --oneline -3
docker run --rm --name tf1017-build --network host --memory 10g --user "$(id -u):$(id -g)" -v $B:/work $IMAGE bash -c '
  set -e; export PATH=/work/zig-aarch64-linux-0.17.0:$PATH ZIG_GLOBAL_CACHE_DIR=/work/zigcache HOME=/work/home
  cd /work/v073/engine; zig version
  zig build install native -Dtarget=aarch64-linux-gnu.2.28 -Doptimize=ReleaseFast -Dnvcc=/usr/local/cuda/bin/nvcc -Dsm=121 2>&1 | tail -40
  zig build fatbins -Dnvcc=/usr/local/cuda/bin/nvcc -Dsm=121 2>&1 | tail -20
  zig build test 2>&1 | tail -20'
mkdir -p $OUT
cp -a zig-out/bin/. zig-out/native/bin/. $OUT/
cp -a zig-out/fatbin/dsv41_rdma.fatbin $OUT/rdma_gather.fatbin
cp -a tools/dsv41-zig/inputs/node_inputs.sh tools/dsv41-zig/inputs/make_token_map.py $OUT/
ls $OUT/tensorfold-native $OUT/tf-dsv41-lanes $OUT/rdma_gather.fatbin
rsync -a --delete $OUT/ nat@spark2.${LOCAL}:$OUT/
echo BUILD_DONE
