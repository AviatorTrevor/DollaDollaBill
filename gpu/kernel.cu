#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "field.cuh"
#include "ec.cuh"
#include "sha256.cuh"
#include "ripemd160.cuh"

__device__ void hash160_dev(const uint8_t *data, uint32_t len, uint8_t out[20]) {
    uint8_t sha[32];
    sha256(data, len, sha);
    ripemd160(sha, 32, out);
}

__device__ int match_targets(const uint8_t h[20], const uint8_t *targets, uint32_t count) {
    for (uint32_t t = 0; t < count; t++) {
        const uint8_t *tgt = targets + t * 20;
        int eq = 1;
        for (int i = 0; i < 20; i++) {
            if (h[i] != tgt[i]) { eq = 0; break; }
        }
        if (eq) return 1;
    }
    return 0;
}

struct GpuControl {
    volatile int running;
    int found;
    uint32_t found_tid;
    unsigned long long found_step;
    uint8_t found_hash[20];
    unsigned long long total_guesses;
};

// GPU clock in nanoseconds; bounds how long one slice of the search runs.
__device__ __forceinline__ unsigned long long gpu_time_ns() {
    unsigned long long t;
    asm volatile("mov.u64 %0, %%globaltimer;" : "=l"(t));
    return t;
}

// One slice of the search. Each thread resumes from d_starts[tid] and d_steps[tid], checks keys
// until slice_ns of GPU time has passed (or the pool is stopped), then saves where it got to so the
// next slice carries on from the following key. The host decides how long to rest between slices,
// which is what keeps the GPU's busy share at the utilization setting.
__global__ void search_kernel(
    GpuControl *ctrl,
    point_aff *d_starts,
    unsigned long long *d_steps,
    const point_aff *d_step,
    const uint8_t *d_targets,
    uint32_t num_targets,
    uint32_t num_threads,
    uint32_t keys_per_batch,
    unsigned long long slice_ns
) {
    uint32_t tid = blockIdx.x * blockDim.x + threadIdx.x;
    if (tid >= num_threads) return;

    point_jac cur;
    cur.x = d_starts[tid].x;
    cur.y = d_starts[tid].y;
    memset(&cur.z, 0, sizeof(u256));
    cur.z.v[0] = 1;

    point_aff step = *d_step;
    unsigned long long my_step = d_steps[tid];

    const unsigned long long slice_begin = gpu_time_ns();
    while (ctrl->running && gpu_time_ns() - slice_begin < slice_ns) {
        for (uint32_t b = 0; b < keys_per_batch; b++) {
            point_aff aff;
            ec_to_affine(&aff, &cur);

            uint8_t compressed[33];
            ec_serialize_compressed(compressed, &aff);

            uint8_t h160[20];
            hash160_dev(compressed, 33, h160);

            if (match_targets(h160, d_targets, num_targets)) {
                if (atomicCAS(&ctrl->found, 0, 1) == 0) {
                    ctrl->found_tid = tid;
                    ctrl->found_step = my_step;
                    for (int i = 0; i < 20; i++) ctrl->found_hash[i] = h160[i];
                }
            }

            ec_add_mixed(&cur, &cur, &step);
            my_step++;
        }

        atomicAdd(&ctrl->total_guesses, (unsigned long long)keys_per_batch);
    }

    // Save the position: cur is the key that comes next, my_step its index.
    point_aff resume;
    ec_to_affine(&resume, &cur);
    d_starts[tid] = resume;
    d_steps[tid] = my_step;
}

// ----- Host-side C API -----

struct GpuPool {
    GpuControl *h_ctrl;
    GpuControl *d_ctrl;
    point_aff *d_starts;
    unsigned long long *d_steps;
    point_aff *d_step;
    uint8_t *d_targets;
    uint32_t num_targets;
    uint32_t num_threads;
    cudaStream_t stream;
};

extern "C" {

struct PoolConfig {
    const uint8_t *compressed_targets;
    uint32_t compressed_count;
    const uint8_t *uncompressed_targets;
    uint32_t uncompressed_count;
    const uint8_t *script_targets;
    uint32_t script_count;
    const uint8_t *start_key;
    uint32_t num_threads;
};

struct PoolStats {
    unsigned long long total_guesses;
    unsigned long long total_guess_ns;
    unsigned long long total_check_ns;
};

struct FoundResult {
    uint8_t found;
    uint8_t private_key[32];
    uint8_t matched_hash[20];
};

__declspec(dllexport) GpuPool* gpu_pool_create(uint32_t num_threads) {
    // Set once per process, before the first CUDA call. Blocking sync makes the host thread sleep
    // while a slice runs instead of spinning a CPU core. Mapped memory is needed for the counters.
    static int device_flags_set = 0;
    if (!device_flags_set) {
        cudaSetDeviceFlags(cudaDeviceScheduleBlockingSync | cudaDeviceMapHost);
        device_flags_set = 1;
    }

    GpuPool *pool = (GpuPool*)calloc(1, sizeof(GpuPool));

    cudaHostAlloc(&pool->h_ctrl, sizeof(GpuControl), cudaHostAllocMapped);
    cudaHostGetDevicePointer(&pool->d_ctrl, pool->h_ctrl, 0);
    memset(pool->h_ctrl, 0, sizeof(GpuControl));
    pool->h_ctrl->running = 1;

    pool->num_threads = num_threads;
    cudaMalloc(&pool->d_starts, num_threads * sizeof(point_aff));
    cudaMalloc(&pool->d_steps, num_threads * sizeof(unsigned long long));
    cudaMemset(pool->d_steps, 0, num_threads * sizeof(unsigned long long));
    cudaMalloc(&pool->d_step, sizeof(point_aff));
    pool->d_targets = NULL;
    pool->num_targets = 0;

    cudaStreamCreate(&pool->stream);
    return pool;
}

// Upload starting points: flat array of (x0[32] y0[32] x1[32] y1[32] ...) big-endian
__declspec(dllexport) void gpu_pool_set_starts(GpuPool *pool,
    const uint8_t *points_be, uint32_t count)
{
    point_aff *h_pts = (point_aff*)malloc(count * sizeof(point_aff));
    for (uint32_t t = 0; t < count; t++) {
        const uint8_t *px = points_be + t * 64;
        const uint8_t *py = px + 32;
        for (int i = 0; i < 8; i++) {
            int off = (7 - i) * 4;
            h_pts[t].x.v[i] = ((uint32_t)px[off]<<24) | ((uint32_t)px[off+1]<<16) |
                               ((uint32_t)px[off+2]<<8) | px[off+3];
            h_pts[t].y.v[i] = ((uint32_t)py[off]<<24) | ((uint32_t)py[off+1]<<16) |
                               ((uint32_t)py[off+2]<<8) | py[off+3];
        }
    }
    cudaMemcpy(pool->d_starts, h_pts, count * sizeof(point_aff), cudaMemcpyHostToDevice);
    free(h_pts);
}

// Upload step point (grid_stride * G) as 64 bytes big-endian (x[32] y[32])
__declspec(dllexport) void gpu_pool_set_step(GpuPool *pool,
    const uint8_t *step_be)
{
    point_aff h_step;
    const uint8_t *px = step_be;
    const uint8_t *py = step_be + 32;
    for (int i = 0; i < 8; i++) {
        int off = (7 - i) * 4;
        h_step.x.v[i] = ((uint32_t)px[off]<<24) | ((uint32_t)px[off+1]<<16) |
                         ((uint32_t)px[off+2]<<8) | px[off+3];
        h_step.y.v[i] = ((uint32_t)py[off]<<24) | ((uint32_t)py[off+1]<<16) |
                         ((uint32_t)py[off+2]<<8) | py[off+3];
    }
    cudaMemcpy(pool->d_step, &h_step, sizeof(point_aff), cudaMemcpyHostToDevice);
}

// Upload target hash160s (flat array of 20-byte hashes)
__declspec(dllexport) void gpu_pool_set_targets(GpuPool *pool,
    const uint8_t *targets, uint32_t count)
{
    if (pool->d_targets) cudaFree(pool->d_targets);
    pool->num_targets = count;
    if (count > 0) {
        cudaMalloc(&pool->d_targets, count * 20);
        cudaMemcpy(pool->d_targets, targets, count * 20, cudaMemcpyHostToDevice);
    }
}

__declspec(dllexport) const char* gpu_pool_get_error() {
    cudaError_t err = cudaGetLastError();
    return cudaGetErrorString(err);
}

// Runs one slice of the search for slice_ns of GPU time and returns once it has finished.
// Returns 0 on success, otherwise a cudaError_t value. Returns at once if the pool was stopped.
__declspec(dllexport) int gpu_pool_run_slice(GpuPool *pool, unsigned long long slice_ns) {
    if (!pool || !pool->h_ctrl || !pool->h_ctrl->running) return 0;

    uint32_t threads_per_block = 256;
    uint32_t blocks = (pool->num_threads + threads_per_block - 1) / threads_per_block;
    uint32_t keys_per_batch = 4;

    cudaGetLastError();
    search_kernel<<<blocks, threads_per_block, 0, pool->stream>>>(
        pool->d_ctrl, pool->d_starts, pool->d_steps, pool->d_step,
        pool->d_targets, pool->num_targets, pool->num_threads,
        keys_per_batch, slice_ns
    );
    cudaError_t err = cudaGetLastError();
    if (err != cudaSuccess) return (int)err;
    return (int)cudaStreamSynchronize(pool->stream);
}

__declspec(dllexport) void gpu_pool_stop(GpuPool *pool) {
    if (!pool || !pool->h_ctrl) return;
    pool->h_ctrl->running = 0;
    cudaStreamSynchronize(pool->stream);
}

__declspec(dllexport) PoolStats gpu_pool_get_stats(const GpuPool *pool) {
    PoolStats s = {0, 0, 0};
    if (pool && pool->h_ctrl) s.total_guesses = pool->h_ctrl->total_guesses;
    return s;
}

// Returns found_tid and found_step packed into FoundResult
// private_key[0..3] = found_tid (LE), private_key[4..11] = found_step (LE)
__declspec(dllexport) FoundResult gpu_pool_check_found(const GpuPool *pool) {
    FoundResult r;
    memset(&r, 0, sizeof(r));
    if (pool && pool->h_ctrl && pool->h_ctrl->found) {
        r.found = 1;
        uint32_t tid = pool->h_ctrl->found_tid;
        unsigned long long step = pool->h_ctrl->found_step;
        memcpy(r.private_key, &tid, 4);
        memcpy(r.private_key + 4, &step, 8);
        memcpy(r.matched_hash, pool->h_ctrl->found_hash, 20);
    }
    return r;
}

__declspec(dllexport) uint32_t gpu_pool_get_num_threads(const GpuPool *pool) {
    return pool ? pool->num_threads : 0;
}

__declspec(dllexport) void gpu_pool_destroy(GpuPool *pool) {
    if (!pool) return;
    gpu_pool_stop(pool);
    if (pool->d_targets) cudaFree(pool->d_targets);
    if (pool->d_starts) cudaFree(pool->d_starts);
    if (pool->d_steps) cudaFree(pool->d_steps);
    if (pool->d_step) cudaFree(pool->d_step);
    if (pool->h_ctrl) cudaFreeHost(pool->h_ctrl);
    if (pool->stream) cudaStreamDestroy(pool->stream);
    free(pool);
}

} // extern "C"
