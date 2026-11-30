/**
 * Minimal typings for the parts of `gifenc` used by `capture.spec.ts`. The package does not ship
 * its own declarations.
 */
declare module "gifenc" {
  /** Options of `GIFEncoderInstance.writeFrame`. */
  interface WriteFrameOptions {
    readonly palette?: readonly (readonly number[])[];
    /** Frame delay in milliseconds. */
    readonly delay?: number;
    /** `-1` for no loop, `0` for an endless loop. */
    readonly repeat?: number;
    readonly first?: boolean;
  }

  /** Streaming GIF encoder. */
  interface GIFEncoderInstance {
    writeFrame(index: Uint8Array, width: number, height: number, options?: WriteFrameOptions): void;
    finish(): void;
    bytes(): Uint8Array;
  }

  interface Gifenc {
    GIFEncoder: () => GIFEncoderInstance;
    quantize: (rgba: Uint8Array | Uint8ClampedArray, maxColors: number) => number[][];
    applyPalette: (
      rgba: Uint8Array | Uint8ClampedArray,
      palette: readonly (readonly number[])[],
    ) => Uint8Array;
  }

  const gifenc: Gifenc;
  export default gifenc;
}
