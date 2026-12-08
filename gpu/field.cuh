#pragma once
#include <stdint.h>

typedef struct { uint32_t v[8]; } u256;

// secp256k1 field prime: p = 2^256 - 0x1000003D1
__constant__ u256 FP = {{
    0xFFFFFC2Fu, 0xFFFFFFFEu, 0xFFFFFFFFu, 0xFFFFFFFFu,
    0xFFFFFFFFu, 0xFFFFFFFFu, 0xFFFFFFFFu, 0xFFFFFFFFu
}};

__device__ __forceinline__ int u256_gte(const u256 *a, const u256 *b) {
    for (int i = 7; i >= 0; i--) {
        if (a->v[i] > b->v[i]) return 1;
        if (a->v[i] < b->v[i]) return 0;
    }
    return 1;
}

__device__ __forceinline__ uint32_t u256_add(u256 *r, const u256 *a, const u256 *b) {
    uint64_t c = 0;
    for (int i = 0; i < 8; i++) {
        c += (uint64_t)a->v[i] + b->v[i];
        r->v[i] = (uint32_t)c;
        c >>= 32;
    }
    return (uint32_t)c;
}

__device__ __forceinline__ uint32_t u256_sub(u256 *r, const u256 *a, const u256 *b) {
    int64_t c = 0;
    for (int i = 0; i < 8; i++) {
        c += (int64_t)a->v[i] - b->v[i];
        r->v[i] = (uint32_t)c;
        c >>= 32;
    }
    return (c < 0) ? 1u : 0u;
}

__device__ void f_add(u256 *r, const u256 *a, const u256 *b) {
    uint32_t carry = u256_add(r, a, b);
    if (carry || u256_gte(r, &FP))
        u256_sub(r, r, &FP);
}

__device__ void f_sub(u256 *r, const u256 *a, const u256 *b) {
    if (u256_sub(r, a, b))
        u256_add(r, r, &FP);
}

// Schoolbook 256x256 → 512, then secp256k1 fast reduction
__device__ void f_mul(u256 *r, const u256 *a, const u256 *b) {
    uint32_t w[16] = {0};
    for (int i = 0; i < 8; i++) {
        uint64_t carry = 0;
        for (int j = 0; j < 8; j++) {
            uint64_t prod = (uint64_t)a->v[i] * b->v[j] + w[i + j] + carry;
            w[i + j] = (uint32_t)prod;
            carry = prod >> 32;
        }
        w[i + 8] = (uint32_t)carry;
    }

    // Reduce: result = w_low + w_high * (2^32 + 977)
    uint64_t acc = (uint64_t)w[0] + (uint64_t)w[8] * 977u;
    r->v[0] = (uint32_t)acc;
    acc >>= 32;
    for (int i = 1; i < 8; i++) {
        acc += (uint64_t)w[i] + (uint64_t)w[i + 8] * 977u + (uint64_t)w[i + 7];
        r->v[i] = (uint32_t)acc;
        acc >>= 32;
    }
    acc += (uint64_t)w[15];

    // Second pass for remaining overflow
    uint64_t ov = acc;
    acc = (uint64_t)r->v[0] + ov * 977u;
    r->v[0] = (uint32_t)acc;
    acc >>= 32;
    acc += (uint64_t)r->v[1] + (ov & 0xFFFFFFFFu);
    r->v[1] = (uint32_t)acc;
    acc >>= 32;
    acc += (uint64_t)r->v[2] + (ov >> 32);
    r->v[2] = (uint32_t)acc;
    acc >>= 32;
    for (int i = 3; i < 8 && acc; i++) {
        acc += (uint64_t)r->v[i];
        r->v[i] = (uint32_t)acc;
        acc >>= 32;
    }
    if (acc || u256_gte(r, &FP))
        u256_sub(r, r, &FP);
}

__device__ void f_sqr(u256 *r, const u256 *a) {
    f_mul(r, a, a);
}

// a^(p-2) via addition chain: 255 squarings + 15 multiplications
// p-2 = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2D
__device__ void f_inv(u256 *r, const u256 *a) {
    u256 x2, x3, x6, x9, x11, x22, x44, x88, x176, x220, x223, t;

    f_sqr(&x2, a);
    f_mul(&x2, &x2, a);        // a^3

    f_sqr(&x3, &x2);
    f_mul(&x3, &x3, a);        // a^7

    t = x3;
    for (int i = 0; i < 3; i++) f_sqr(&t, &t);
    f_mul(&x6, &t, &x3);       // a^63

    t = x6;
    for (int i = 0; i < 3; i++) f_sqr(&t, &t);
    f_mul(&x9, &t, &x3);       // a^511

    t = x9;
    f_sqr(&t, &t); f_sqr(&t, &t);
    f_mul(&x11, &t, &x2);      // a^2047

    t = x11;
    for (int i = 0; i < 11; i++) f_sqr(&t, &t);
    f_mul(&x22, &t, &x11);

    t = x22;
    for (int i = 0; i < 22; i++) f_sqr(&t, &t);
    f_mul(&x44, &t, &x22);

    t = x44;
    for (int i = 0; i < 44; i++) f_sqr(&t, &t);
    f_mul(&x88, &t, &x44);

    t = x88;
    for (int i = 0; i < 88; i++) f_sqr(&t, &t);
    f_mul(&x176, &t, &x88);

    t = x176;
    for (int i = 0; i < 44; i++) f_sqr(&t, &t);
    f_mul(&x220, &t, &x44);

    t = x220;
    for (int i = 0; i < 3; i++) f_sqr(&t, &t);
    f_mul(&x223, &t, &x3);

    // Assembly: p-2 = 2^256 - 2^32 - 979
    t = x223;
    for (int i = 0; i < 23; i++) f_sqr(&t, &t);
    f_mul(&t, &t, &x22);
    for (int i = 0; i < 5; i++) f_sqr(&t, &t);
    f_mul(&t, &t, a);
    for (int i = 0; i < 3; i++) f_sqr(&t, &t);
    f_mul(&t, &t, &x2);
    for (int i = 0; i < 2; i++) f_sqr(&t, &t);
    f_mul(r, &t, a);
}
