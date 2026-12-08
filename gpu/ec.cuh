#pragma once
#include "field.cuh"

typedef struct { u256 x, y; } point_aff;
typedef struct { u256 x, y, z; } point_jac;

// Mixed addition: Jacobian P + Affine Q → Jacobian R
// Cost: 8 mul + 3 sqr.  Assumes Q is not the point at infinity.
__device__ void ec_add_mixed(point_jac *r, const point_jac *p, const point_aff *q) {
    u256 z2, u2, s2, h, hh, i, j, rr, v, t;

    f_sqr(&z2, &p->z);         // Z1^2
    f_mul(&u2, &q->x, &z2);    // U2 = X2*Z1^2
    f_mul(&s2, &q->y, &z2);
    f_mul(&s2, &s2, &p->z);    // S2 = Y2*Z1^3

    f_sub(&h, &u2, &p->x);     // H = U2 - X1
    f_sqr(&hh, &h);             // HH = H^2
    f_add(&i, &hh, &hh);        // 2*HH
    f_add(&i, &i, &i);          // I = 4*HH
    f_mul(&j, &h, &i);          // J = H*I
    f_sub(&rr, &s2, &p->y);
    f_add(&rr, &rr, &rr);       // r = 2*(S2 - Y1)
    f_mul(&v, &p->x, &i);       // V = X1*I

    // X3 = r^2 - J - 2*V
    f_sqr(&r->x, &rr);
    f_sub(&r->x, &r->x, &j);
    f_sub(&r->x, &r->x, &v);
    f_sub(&r->x, &r->x, &v);

    // Y3 = r*(V - X3) - 2*Y1*J
    // Compute Y1*J before overwriting r->y (which aliases p->y when r == p)
    u256 y1j;
    f_mul(&y1j, &p->y, &j);
    f_sub(&t, &v, &r->x);
    f_mul(&r->y, &rr, &t);
    f_sub(&r->y, &r->y, &y1j);
    f_sub(&r->y, &r->y, &y1j);

    // Z3 = 2*Z1*H  (since Z2=1 for affine Q)
    f_mul(&r->z, &p->z, &h);
    f_add(&r->z, &r->z, &r->z);
}

// Convert Jacobian → Affine (requires field inversion of Z)
__device__ void ec_to_affine(point_aff *r, const point_jac *p) {
    u256 zi, zi2, zi3;
    f_inv(&zi, &p->z);
    f_sqr(&zi2, &zi);
    f_mul(&zi3, &zi2, &zi);
    f_mul(&r->x, &p->x, &zi2);
    f_mul(&r->y, &p->y, &zi3);
}

// Serialize compressed public key (33 bytes, big-endian x with prefix)
__device__ void ec_serialize_compressed(uint8_t out[33], const point_aff *p) {
    out[0] = (p->y.v[0] & 1) ? 0x03 : 0x02;
    for (int i = 7; i >= 0; i--) {
        int off = 1 + (7 - i) * 4;
        out[off]     = (uint8_t)(p->x.v[i] >> 24);
        out[off + 1] = (uint8_t)(p->x.v[i] >> 16);
        out[off + 2] = (uint8_t)(p->x.v[i] >> 8);
        out[off + 3] = (uint8_t)(p->x.v[i]);
    }
}
