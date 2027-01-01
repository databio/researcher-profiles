import { describe, expect, it, beforeEach } from "vitest";
import { useStore } from "../src/store";

const SPEC = "st:all-MiniLM-L6-v2";
const centroidsFor = (spec: string) => useStore.getState().centroids.get(spec) ?? null;
const A = "https://a.example.org/api/v1/collection.json";
const B = "https://b.example.org/api/v1/collection.json";

function rows(...vs: number[][]): Float32Array {
  return new Float32Array(vs.flat());
}

describe("centroids from two sources with the same model", () => {
  beforeEach(() => {
    useStore.setState({
      sources: [],
      cards: [],
      failures: [],
      centroids: new Map(),
      centroidSets: new Map(),
    });
  });

  it("keeps both sources' rows in one group", () => {
    useStore.setCentroids(A, SPEC, rows([1, 0], [0, 1]), 2, ["a1", "a2"]);
    useStore.setCentroids(B, SPEC, rows([1, 1]), 2, ["b1"]);
    const data = centroidsFor(SPEC)!;
    expect(data.order).toEqual(["a1", "a2", "b1"]);
    expect(Array.from(data.vectors)).toEqual([1, 0, 0, 1, 1, 1]);
    // Row views off the buffer (as Similar Researchers does) line up.
    const b1 = new Float32Array(data.vectors.buffer, 2 * 2 * 4, 2);
    expect(Array.from(b1)).toEqual([1, 1]);
  });

  it("removing one source removes only its rows", () => {
    useStore.setCentroids(A, SPEC, rows([1, 0], [0, 1]), 2, ["a1", "a2"]);
    useStore.setCentroids(B, SPEC, rows([1, 1]), 2, ["b1"]);
    useStore.removeSource(A);
    expect(centroidsFor(SPEC)!.order).toEqual(["b1"]);
    useStore.removeSource(B);
    expect(centroidsFor(SPEC)).toBeNull();
  });

  it("keeps the first row of a profile loaded from both sources", () => {
    useStore.setCentroids(A, SPEC, rows([1, 0]), 2, ["same"]);
    useStore.setCentroids(B, SPEC, rows([0, 1], [1, 1]), 2, ["same", "b2"]);
    const data = centroidsFor(SPEC)!;
    expect(data.order).toEqual(["same", "b2"]);
    expect(Array.from(data.vectors)).toEqual([1, 0, 1, 1]);
  });

  it("skips a source whose dim differs and records a failure", () => {
    useStore.setCentroids(A, SPEC, rows([1, 0]), 2, ["a1"]);
    useStore.setCentroids(B, SPEC, rows([1, 0, 0]), 3, ["b1"]);
    expect(centroidsFor(SPEC)!.order).toEqual(["a1"]);
    expect(useStore.getState().failures.map((f) => f.url)).toEqual([B]);
  });

  it("throws when the vectors do not fill the rows, and stores nothing", () => {
    // 3 floats for 2 rows of dim 3 (needs 6).
    expect(() => useStore.setCentroids(A, "bad", rows([1, 0, 0]), 3, ["a", "b"])).toThrow(
      "byte length mismatch",
    );
    expect(centroidsFor("bad")).toBeNull();
  });
});
