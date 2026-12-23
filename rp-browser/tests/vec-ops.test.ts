import { describe, it, expect } from "vitest";
import { cosine, kmeans } from "../src/vec/ops";

// Helper: build a unit vector along axis `i` in `dim` dimensions.
function basisVec(dim: number, i: number): Float32Array {
  const v = new Float32Array(dim);
  v[i] = 1;
  return v;
}

// Helper: normalize a Float32Array in place.
function normalize(v: Float32Array): Float32Array {
  let norm = 0;
  for (let i = 0; i < v.length; i++) norm += v[i] * v[i];
  norm = Math.sqrt(norm);
  for (let i = 0; i < v.length; i++) v[i] /= norm;
  return v;
}

describe("cosine", () => {
  it.each([
    { name: "identical unit vectors", a: basisVec(4, 0), b: basisVec(4, 0), expected: 1.0, digits: 6 },
    { name: "orthogonal unit vectors", a: basisVec(4, 0), b: basisVec(4, 1), expected: 0.0, digits: 6 },
    {
      name: "45 degrees apart",
      a: normalize(new Float32Array([1, 1, 0])),
      b: normalize(new Float32Array([1, 0, 0])),
      expected: Math.SQRT1_2,
      digits: 4,
    },
  ])("$name", ({ a, b, expected, digits }) => {
    expect(cosine(a, b)).toBeCloseTo(expected, digits);
  });

  it("throws on dimension mismatch", () => {
    const a = new Float32Array([1, 0, 0]);
    const b = new Float32Array([1, 0]);
    expect(() => cosine(a, b)).toThrow("dimension mismatch");
  });
});

describe("kmeans", () => {
  it("assigns clearly separated clusters correctly with k=2", () => {
    const dim = 2;
    // Cluster A: points near [10, 0]
    // Cluster B: points near [0, 10]
    const vecs = new Float32Array([
      10, 0.1,
      10, -0.1,
      9.9, 0,
      0.1, 10,
      -0.1, 10,
      0, 9.9,
    ]);

    const clusters = kmeans(vecs, dim, 2);
    expect(clusters.length).toBe(2);

    // Each cluster should have exactly 3 members
    const sizes = clusters.map((c) => c.members.length).sort();
    expect(sizes).toEqual([3, 3]);

    // Members 0-2 should be in one cluster, 3-5 in another
    const clusterOfFirst = clusters.find((c) => c.members.includes(0))!;
    expect(clusterOfFirst.members).toContain(1);
    expect(clusterOfFirst.members).toContain(2);

    const clusterOfLast = clusters.find((c) => c.members.includes(3))!;
    expect(clusterOfLast.members).toContain(4);
    expect(clusterOfLast.members).toContain(5);
  });

  it("handles k >= n by assigning each point its own cluster", () => {
    const dim = 2;
    const vecs = new Float32Array([1, 0, 0, 1]);
    const clusters = kmeans(vecs, dim, 5);
    expect(clusters).toHaveLength(2);
    expect(clusters[0].members).toEqual([0]);
    expect(clusters[1].members).toEqual([1]);
  });

  it("returns empty array for empty input", () => {
    const clusters = kmeans(new Float32Array(0), 3, 2);
    expect(clusters).toEqual([]);
  });

  it("every index appears in exactly one cluster", () => {
    const dim = 2;
    const n = 20;
    const vecs = new Float32Array(n * dim);
    for (let i = 0; i < n * dim; i++) vecs[i] = i;

    const clusters = kmeans(vecs, dim, 4);
    const allMembers = clusters.flatMap((c) => c.members).sort((a, b) => a - b);
    expect(allMembers).toEqual(Array.from({ length: n }, (_, i) => i));
  });

  it("exemplar is always a member of its cluster", () => {
    const dim = 2;
    const vecs = new Float32Array([1, 0, 0, 1, 1, 1, 0.5, 0.5]);
    const clusters = kmeans(vecs, dim, 2);
    for (const c of clusters) {
      expect(c.members).toContain(c.exemplar);
    }
  });
});
