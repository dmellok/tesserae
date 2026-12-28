/* Copyright (c) 2026 Janos P Toth. See MIT_NOTICE in dbs.py.
 * The dot search: Direct Binary Search (Analoui & Allebach 1992).
 *
 * It starts from a rough pattern and visits every dot in a random order. At each dot it tries every shade the dot may
 * take, and trading places with each of its 8 neighbors, and keeps the change that brings the picture closest to the
 * target AS SEEN THROUGH THE EYE'S BLUR. It stops when nothing improves any more, or after `passes` rounds.
 *
 * What a dot shows: its own shade, plus a small shift for each of its 4 side neighbors (the frame's measured table).
 *     R(p) = shade[s_p] + sum over the 4 neighbors q of pair[s_p][s_q]
 *     f(p) = M_p R(p) - t_p          the error at p, in lightness and two color channels (M_p: a 3x3 matrix per dot)
 *     E    = sum over channels of f' K f, with K the eye's blur of that channel, correlated with itself
 * A change that moves f by d costs d'Kd + 2 d'(Kf); Kf is kept up to date, so one try costs a few multiplications.
 */
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>

typedef struct {
    const double *shade, *pair;     /* n x 3; n x n x 3 */
    int n;                          /* how many shades */
    unsigned char *s;               /* the pattern: one shade number per dot */
    int H, W;
    const double *M;                /* a 3x3 matrix per dot */
    const double *eye[3];           /* eye[c]: (2R+1) x (2R+1) weights */
    int R[3];
    double *Kf[3];
} ctx;

typedef struct {                    /* the dots whose error changes, and by how much */
    int n, y[10], x[10];
    double d[10][3];
} change;

static const int SIDE[5][2] = {{0, 0}, {-1, 0}, {1, 0}, {0, -1}, {0, 1}};
static const int AROUND[8][2] = {{-1, -1}, {-1, 0}, {-1, 1}, {0, -1}, {0, 1}, {1, -1}, {1, 0}, {1, 1}};
#define EYE(c, dy, dx) (C->eye[c][((dy) + C->R[c]) * (2 * C->R[c] + 1) + (dx) + C->R[c]])

/* what dot (y, x) shows if dot p1 had shade v1 and dot p2 had shade v2 (-1: as it is) */
static void shows(const ctx *C, int y, int x, ptrdiff_t p1, int v1, ptrdiff_t p2, int v2, double *R) {
#define S(q) ((q) == p1 ? v1 : (q) == p2 ? v2 : (int)C->s[q])
    const int a = S((ptrdiff_t)y * C->W + x);
    double e[3] = {0, 0, 0};
    for (int k = 1; k < 5; k++) {
        const int yy = y + SIDE[k][0], xx = x + SIDE[k][1];
        if (yy < 0 || yy >= C->H || xx < 0 || xx >= C->W) continue;
        const double *d = C->pair + ((ptrdiff_t)a * C->n + S((ptrdiff_t)yy * C->W + xx)) * 3;
        for (int c = 0; c < 3; c++) e[c] += d[c];
    }
    for (int c = 0; c < 3; c++) {
        const double v = C->shade[a * 3 + c] + e[c];
        R[c] = v < 1e-4 ? 1e-4 : v > 1 ? 1 : v;
    }
#undef S
}

/* the change if p takes shade b (and q takes shade a, unless q < 0), and what it costs (below 0: better) */
static double cost(const ctx *C, ptrdiff_t p, int b, ptrdiff_t q, int a, change *m) {
    const int H = C->H, W = C->W;
    double E = 0;
    m->n = 0;
    for (int w = 0; w < (q < 0 ? 1 : 2); w++)
        for (int k = 0; k < 5; k++) {
            const ptrdiff_t o = w ? q : p;
            const int y = (int)(o / W) + SIDE[k][0], x = (int)(o % W) + SIDE[k][1];
            if (y < 0 || y >= H || x < 0 || x >= W) continue;
            int i = 0;
            while (i < m->n && (m->y[i] != y || m->x[i] != x)) i++;
            if (i < m->n) continue;
            double R1[3], R0[3];
            const double *M = C->M + ((ptrdiff_t)y * W + x) * 9;
            shows(C, y, x, p, b, q, a, R1);
            shows(C, y, x, -1, 0, -1, 0, R0);
            for (int c = 0; c < 3; c++) R1[c] -= R0[c];
            for (int c = 0; c < 3; c++)
                m->d[i][c] = M[c * 3] * R1[0] + M[c * 3 + 1] * R1[1] + M[c * 3 + 2] * R1[2];
            m->y[i] = y;
            m->x[i] = x;
            m->n++;
        }
    for (int c = 0; c < 3; c++)
        for (int i = 0; i < m->n; i++) {
            E += m->d[i][c] * m->d[i][c] * EYE(c, 0, 0) +
                 2 * m->d[i][c] * C->Kf[c][(ptrdiff_t)m->y[i] * W + m->x[i]];
            for (int j = i + 1; j < m->n; j++)
                E += 2 * m->d[i][c] * m->d[j][c] * EYE(c, m->y[j] - m->y[i], m->x[j] - m->x[i]);
        }
    return E;
}

/* add d, at dot (y, x) of channel c, into Kf */
static void spread(const ctx *C, int c, int y, int x, double d) {
    const int R = C->R[c];
    for (int dy = y < R ? -y : -R; dy <= R && y + dy < C->H; dy++)
        for (int dx = x < R ? -x : -R; dx <= R && x + dx < C->W; dx++)
            C->Kf[c][(ptrdiff_t)(y + dy) * C->W + x + dx] += EYE(c, dy, dx) * d;
}

/* s: the pattern, improved in place. order: the dots in visiting order. allow: per dot, one bit per shade it may take
 * (at most 64 shades). -> the number of changes made, -1 = out of memory */
int search(const double *shade, const double *pair, int n, unsigned char *s, const int *order, int H, int W,
           const double *eyeL, int RL, const double *eyeC, int RC, int passes, const uint64_t *allow,
           const double *M, const double *t) {
    const ptrdiff_t N = (ptrdiff_t)H * W;
    const int reach = (RL > RC ? RL : RC) + 4;
    int total = 0;
    double *Kf = calloc((size_t)N * 3, sizeof *Kf);
    long long *seen = malloc((size_t)N * sizeof *seen), *touched = malloc((size_t)N * sizeof *touched);
    if (!Kf || !seen || !touched) {
        free(Kf);
        free(seen);
        free(touched);
        return -1;
    }
    ctx ctx_ = {shade, pair, n, s, H, W, M, {eyeL, eyeC, eyeC}, {RL, RC, RC}, {Kf, Kf + N, Kf + 2 * N}};
    const ctx *C = &ctx_;
    for (ptrdiff_t p = 0; p < N; p++) {
        double R[3];
        const double *m = M + p * 9;
        seen[p] = touched[p] = -1;
        shows(C, (int)(p / W), (int)(p % W), -1, 0, -1, 0, R);
        for (int c = 0; c < 3; c++)
            spread(C, c, (int)(p / W), (int)(p % W),
                   m[c * 3] * R[0] + m[c * 3 + 1] * R[1] + m[c * 3 + 2] * R[2] - t[p * 3 + c]);
    }
    for (int pass = 0, made = 1; pass < passes && made; pass++, total += made) {
        made = 0;
        for (ptrdiff_t k = 0; k < N; k++) {
            const ptrdiff_t p = order[k];
            const long long now = (long long)pass * N + k;
            if (seen[p] > touched[p]) continue; /* nothing within reach changed since the last visit */
            seen[p] = now;
            const int y = (int)(p / W), x = (int)(p % W), a = s[p];
            int shade_new = a;
            ptrdiff_t partner = -1;
            double best = 0;
            change try_, win = {0};
            for (int b = 0; b < n; b++) {
                if (b == a || !(allow[p] >> b & 1)) continue;
                const double E = cost(C, p, b, -1, 0, &try_);
                if (E < best) {
                    best = E;
                    win = try_;
                    shade_new = b;
                }
            }
            for (int i = 0; i < 8; i++) {
                const int yy = y + AROUND[i][0], xx = x + AROUND[i][1];
                if (yy < 0 || yy >= H || xx < 0 || xx >= W) continue;
                const ptrdiff_t q = (ptrdiff_t)yy * W + xx;
                const int b = s[q];
                if (b == a || !(allow[p] >> b & 1) || !(allow[q] >> a & 1)) continue;
                const double E = cost(C, p, b, q, a, &try_);
                if (E < best) {
                    best = E;
                    win = try_;
                    shade_new = b;
                    partner = q;
                }
            }
            if (shade_new == a) continue;
            s[p] = (unsigned char)shade_new;
            if (partner >= 0) s[partner] = (unsigned char)a;
            for (int i = 0; i < win.n; i++)
                for (int c = 0; c < 3; c++) spread(C, c, win.y[i], win.x[i], win.d[i][c]);
            for (int yy = y < reach ? 0 : y - reach; yy <= y + reach && yy < H; yy++)
                for (int xx = x < reach ? 0 : x - reach; xx <= x + reach && xx < W; xx++)
                    touched[(ptrdiff_t)yy * W + xx] = now;
            made++;
        }
    }
    free(Kf);
    free(seen);
    free(touched);
    return total;
}
