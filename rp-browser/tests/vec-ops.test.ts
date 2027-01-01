import { describe, it, expect } from "vitest";
import { cosine } from "../src/vec/ops";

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
