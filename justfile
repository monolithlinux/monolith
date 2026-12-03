# Monolith maintainer tasks. Run `just` to list.

set shell := ["bash", "-euo", "pipefail", "-c"]

export BB_REGISTRY := "ghcr.io"
export BB_REGISTRY_NAMESPACE := "monolithlinux"

_default:
    @just --list

# Build a recipe locally.
build recipe="recipes/recipe-kde.yml":
    bluebuild build {{recipe}}

# Build a live ISO into .iso/ using the same path as Generate ISO.
generate-iso image="ghcr.io/monolithlinux/kde:latest":
    mkdir -p .iso
    sudo podman build \
        --cap-add sys_admin --security-opt label=disable --squash \
        --build-arg BASE_IMAGE={{image}} \
        -t localhost/monolith-live:latest \
        -f iso/Containerfile iso/
    sudo podman run --rm \
        --cap-add sys_admin --security-opt label=disable \
        -v ./iso/build_iso.sh:/src/build_iso.sh:ro \
        --mount type=image,source=localhost/monolith-live:latest,dst=/rootfs \
        -v ./.iso:/output \
        quay.io/fedora/fedora:latest \
        bash /src/build_iso.sh
