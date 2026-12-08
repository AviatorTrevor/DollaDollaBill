#pragma once
#include <stdint.h>

#define ROL32(x, n) (((x) << (n)) | ((x) >> (32-(n))))

__device__ static uint32_t rmd_f(uint32_t j, uint32_t x, uint32_t y, uint32_t z) {
    if (j < 16) return x ^ y ^ z;
    if (j < 32) return (x & y) | (~x & z);
    if (j < 48) return (x | ~y) ^ z;
    if (j < 64) return (x & z) | (y & ~z);
    return x ^ (y | ~z);
}

__constant__ uint32_t RMD_KL[5] = {0x00000000,0x5a827999,0x6ed9eba1,0x8f1bbcdc,0xa953fd4e};
__constant__ uint32_t RMD_KR[5] = {0x50a28be6,0x5c4dd124,0x6d703ef3,0x7a6d76e9,0x00000000};

__constant__ uint8_t RMD_RL[80] = {
    0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,
    7,4,13,1,10,6,15,3,12,0,9,5,2,14,11,8,
    3,10,14,4,9,15,8,1,2,7,0,6,13,11,5,12,
    1,9,11,10,0,8,12,4,13,3,7,15,14,5,6,2,
    4,0,5,9,7,12,2,10,14,1,3,8,11,6,15,13
};
__constant__ uint8_t RMD_RR[80] = {
    5,14,7,0,9,2,11,4,13,6,15,8,1,10,3,12,
    6,11,3,7,0,13,5,10,14,15,8,12,4,9,1,2,
    15,5,1,3,7,14,6,9,11,8,12,2,10,0,4,13,
    8,6,4,1,3,11,15,0,5,12,2,13,9,7,10,14,
    12,15,10,4,1,5,8,7,6,2,13,14,0,3,9,11
};
__constant__ uint8_t RMD_SL[80] = {
    11,14,15,12,5,8,7,9,11,13,14,15,6,7,9,8,
    7,6,8,13,11,9,7,15,7,12,15,9,11,7,13,12,
    11,13,6,7,14,9,13,15,14,8,13,6,5,12,7,5,
    11,12,14,15,14,15,9,8,9,14,5,6,8,6,5,12,
    9,15,5,11,6,8,13,12,5,12,13,14,11,8,5,6
};
__constant__ uint8_t RMD_SR[80] = {
    8,9,9,11,13,15,15,5,7,7,8,11,14,14,12,6,
    9,13,15,7,12,8,9,11,7,7,12,7,6,15,13,11,
    9,7,15,11,8,6,6,14,12,13,5,14,13,13,7,5,
    15,5,8,11,14,14,6,14,6,9,12,9,12,5,15,8,
    8,5,12,9,12,5,14,6,8,13,6,5,15,13,11,11
};

// RIPEMD-160 for messages up to 55 bytes (one block)
__device__ void ripemd160(const uint8_t *msg, uint32_t len, uint8_t hash[20]) {
    uint8_t block[64];
    for (uint32_t i = 0; i < len; i++) block[i] = msg[i];
    block[len] = 0x80;
    for (uint32_t i = len + 1; i < 56; i++) block[i] = 0;
    uint64_t bits = (uint64_t)len * 8;
    // Little-endian length
    block[56] = (uint8_t)(bits);
    block[57] = (uint8_t)(bits >> 8);
    block[58] = (uint8_t)(bits >> 16);
    block[59] = (uint8_t)(bits >> 24);
    block[60] = (uint8_t)(bits >> 32);
    block[61] = (uint8_t)(bits >> 40);
    block[62] = (uint8_t)(bits >> 48);
    block[63] = (uint8_t)(bits >> 56);

    // Parse as 16 little-endian words
    uint32_t x[16];
    for (int i = 0; i < 16; i++) {
        int off = i * 4;
        x[i] = (uint32_t)block[off] | ((uint32_t)block[off+1] << 8) |
               ((uint32_t)block[off+2] << 16) | ((uint32_t)block[off+3] << 24);
    }

    uint32_t al = 0x67452301, bl = 0xefcdab89, cl = 0x98badcfe, dl = 0x10325476, el = 0xc3d2e1f0;
    uint32_t ar = al, br = bl, cr = cl, dr = dl, er = el;

    for (int j = 0; j < 80; j++) {
        uint32_t fl = rmd_f(j, bl, cl, dl);
        uint32_t tl = ROL32(al + fl + x[RMD_RL[j]] + RMD_KL[j / 16], RMD_SL[j]) + el;
        al = el; el = dl; dl = ROL32(cl, 10); cl = bl; bl = tl;

        uint32_t fr = rmd_f(79 - j, br, cr, dr);
        uint32_t tr = ROL32(ar + fr + x[RMD_RR[j]] + RMD_KR[j / 16], RMD_SR[j]) + er;
        ar = er; er = dr; dr = ROL32(cr, 10); cr = br; br = tr;
    }

    uint32_t h0 = 0xefcdab89 + cl + dr;
    uint32_t h1 = 0x98badcfe + dl + er;
    uint32_t h2 = 0x10325476 + el + ar;
    uint32_t h3 = 0xc3d2e1f0 + al + br;
    uint32_t h4 = 0x67452301 + bl + cr;

    // Output little-endian
    uint32_t state[5] = {h0, h1, h2, h3, h4};
    for (int i = 0; i < 5; i++) {
        hash[i*4]   = (uint8_t)(state[i]);
        hash[i*4+1] = (uint8_t)(state[i] >> 8);
        hash[i*4+2] = (uint8_t)(state[i] >> 16);
        hash[i*4+3] = (uint8_t)(state[i] >> 24);
    }
}
