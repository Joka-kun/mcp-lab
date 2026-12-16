variable "LAB_IMAGE" { default = "" }
variable "NODE_IMAGE" { default = "" }
variable "RUST_IMAGE" {
    default = ""
    validation {
        condition = length([
            for ref in [LAB_IMAGE, NODE_IMAGE, RUST_IMAGE] : ref
            if can(regex("^[a-zA-Z0-9][a-zA-Z0-9._:/-]*@sha256:[0-9a-f]{64}$", ref))
        ]) == 3
        error_message = "Set LAB_IMAGE, NODE_IMAGE and RUST_IMAGE to immutable repository@sha256 digests."
    }
}
variable "RUST_TOOLCHAIN" {
    default = ""
    validation {
        condition = can(regex("^[a-zA-Z0-9][a-zA-Z0-9._-]*$", RUST_TOOLCHAIN))
        error_message = "Set RUST_TOOLCHAIN to the exact toolchain directory in RUST_IMAGE."
    }
}
variable "WORKER_PLATFORM" {
    default = ""
    validation {
        condition = contains(["linux/amd64", "linux/arm64"], WORKER_PLATFORM)
        error_message = "Select one native WORKER_PLATFORM: linux/amd64 or linux/arm64."
    }
}
variable "WORKER_RELEASE" {
    default = ""
    validation {
        condition = can(regex("^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,121}$", WORKER_RELEASE))
        error_message = "Set WORKER_RELEASE to a unique Docker tag suffix for this platform."
    }
}

# Run from a disposable directory with only Dockerfile.worker and an empty context/.
target "workers" {
    matrix = { lang = ["node", "rust", "mixed"] }
    name = "${lang}-worker"
    context = "cwd://context"
    dockerfile = "cwd://Dockerfile.worker"
    target = "${lang}-worker"
    platforms = [WORKER_PLATFORM]
    args = {
        LAB_IMAGE = LAB_IMAGE
        NODE_IMAGE = NODE_IMAGE
        RUST_IMAGE = RUST_IMAGE
        RUST_TOOLCHAIN = RUST_TOOLCHAIN
    }
    tags = ["mcp-lab-worker:${lang}-${WORKER_RELEASE}"]
    output = ["type=docker"]
}
