# images (`racksdock_node.images`, `image-build/`, `container-image/`)

How the catalog images are built, signed and published. A miner does not need this page: a node downloads the signed images by itself
([catalog sync](host-agent.md#catalog-sync)).

| Template | What is in it |
|---|---|
| `ubuntu24.04` | Ubuntu, SSH, Docker, the node agent |
| `ubuntu24.04-cuda13.0` | the same with a CUDA toolkit; the name carries the version |
| `pytorch-2.9-cuda13.0` | the same with PyTorch and JupyterLab |
| `verify` | benchmarks and diagnostics for the hardware tests; not offered to renters |

Every image also has NVIDIA's attestation tool `nvattest`, which the node agent needs.

## VM images (`image-build/`)

`image-build/build.sh <os> <release> [driver] [cuda]` writes `<os>_<release>.qcow2`. It

- starts from the Ubuntu cloud image and enlarges its disk,
- installs the packages in `image-build/packages/base.txt`, plus `image-build/packages/<os>.txt` if there is one,
- copies `image-build/overlay/` into the image,
- installs the NVIDIA driver with open kernel modules. The version you ask for comes first, then the same branch, then the proprietary
  driver of that branch, then the newest branch; it prints a warning when it takes another one,
- installs Fabric Manager if there is a package for that driver, the NVIDIA container toolkit and, for templates with CUDA, the CUDA toolkit,
- compiles STREAM,
- installs the node agent into `/opt/racksdock/venv`, with its dependencies fetched for the Python of the image (3.12 on Ubuntu 24.04, 3.11 on
  22.04).

You need a Linux machine with qemu-utils, libguestfs (`virt-customize`, `virt-resize`), Python 3.11 or newer, network access and
`racksdock-subnet` checked out next to this repository.

## Container images (`container-image/`)

`container-image/build.sh <os> <release>` builds `racksdock/<os>:<release>` with Docker, on Ubuntu 24.04. `ubuntu24.04` starts from
`ubuntu:24.04`; `verify` and the CUDA and PyTorch templates start from NVIDIA's CUDA image. There is no NVIDIA driver inside: the container
toolkit adds the driver of the host at the start.

## Tools inside the images

In `image-build/overlay/usr/local/bin/`, for both kinds of image:

- `racksdock-launch` runs the renter's startup script or Docker container from `/etc/racksdock/launch.json` and writes the result to
  `/run/racksdock/launch.status`.
- `racksdock-memtest` fills and checks the memory of all GPUs through the CUDA driver and measures the write bandwidth. `--quick` also looks
  for a marker left by an earlier rental.
- `racksdock-ramtest` does the same for the main memory. `racksdock-marker` writes and finds the markers. `racksdock-stream` measures memory
  bandwidth when STREAM is not compiled.
- `racksdock-train-bench` and `racksdock-infer-bench` start the workload containers `racksdock/train-bench:pinned` and
  `racksdock/infer-bench:pinned`. Those containers are not part of this repository.

The `verify` images also have DCGM, fio, iperf3, sysbench, memtester, nccl-tests and nvbandwidth. DCGM is
`datacenter-gpu-manager-4-cuda-all`, because DCGM loads the plugins that match the driver of the **host**: with only the `-cuda13` package,
`dcgmi diag` stops with "Cannot load plugins" on a host with a CUDA 12 driver.

## Signing and publishing a release

The manifest lists every image with its version and hash and is signed with the catalog key. A node uses only images that match it. This
example builds and signs a release with one image of each kind. Start with an empty directory: every `.qcow2` file in it goes into the
manifest.

```
IMAGES=/srv/racksdock-release; RELEASE=v2027.01.1
OUT_DIR=$IMAGES image-build/build.sh ubuntu24.04 $RELEASE 580.82.07
container-image/build.sh ubuntu24.04 $RELEASE

racksdock-images manifest build $IMAGES $RELEASE --out $IMAGES/manifest.json --driver 580.82.07 --containers --archive
racksdock-images manifest sign $IMAGES/manifest.json catalog.key --out $IMAGES/manifest.signed.json --pub-out $IMAGES/catalog.pub
racksdock-images manifest verify $IMAGES/manifest.signed.json "$(cat $IMAGES/catalog.pub)" --image-dir $IMAGES
racksdock-images manifest os-options $IMAGES/manifest.signed.json "$(cat $IMAGES/catalog.pub)" > $IMAGES/catalog.json
```

- `--containers` adds the Docker images of this release, `--archive` also saves them as files that nodes can download.
- `sign` creates the key if the file does not exist. Keep it: nodes remember the public key and refuse another one.
- `os-options` writes the list of templates for the platform.
- The platform serves `manifest.signed.json`, `catalog.pub`, the `.qcow2` files and the container archives from one directory.

A patch release rebuilds only some templates. An image that did not change can keep its old file: its manifest entry has the new version and
the old file name, and nodes that already have the file do not download it again.

Image builds do not run in CI. The manifest and sync code is tested there.
