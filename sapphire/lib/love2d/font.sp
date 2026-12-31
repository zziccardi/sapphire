// Sapphire Love2D bindings -- font subsystem

import lib.love2d.enums;
import lib.love2d.filesystem;
import lib.love2d.image;

export {
  FontModule,
  GlyphData,
  Rasterizer,
}

// Individual rasterized glyph pixel buffer and metrics handle.
@extern
trait GlyphData {
  func getAdvance(): int;
  func getBearing(): int, int;
  func getBoundingBox(): int, int, int, int;
  func getDimensions(): int, int;
  func getFormat(): enums.PixelFormat;
  func getGlyph(): int;
  func getGlyphString(): String;
  func getHeight(): int;
  func getWidth(): int;
  func getSize(): int;
  func getString(): String;

  @export("clone")
  func cloneGlyphData(): GlyphData;

  func release(): bool;
}

// Font rasterizer handle producing GlyphData and Font instances.
@extern
trait Rasterizer {
  func getAdvance(): int;
  func getAscent(): int;
  func getDescent(): int;
  func getGlyphCount(): int;
  func getGlyphData(glyph: String): GlyphData;

  @export("getGlyphData")
  func getGlyphDataByCode(codepoint: int): GlyphData;

  func getHeight(): int;
  func getLineHeight(): int;
  func hasGlyphs(glyph: String): bool;
  func release(): bool;
}

// Love2D font rasterization subsystem interface (love.font).
@extern
trait FontModule {
  static func newRasterizer(filename: String): Rasterizer;

  @export("newRasterizer")
  static func newRasterizerSized(
      filename: String,
      size: int,
      hinting: enums.HintingMode = enums.HintingMode.Normal,
      dpi_scale: float? = none): Rasterizer;

  @export("newRasterizer")
  static func newRasterizerFromFileData(
      file_data: filesystem.FileData,
      size: int = 12,
      hinting: enums.HintingMode = enums.HintingMode.Normal,
      dpi_scale: float? = none): Rasterizer;

  static func newTrueTypeRasterizer(
      size: int = 12,
      hinting: enums.HintingMode = enums.HintingMode.Normal,
      dpi_scale: float? = none): Rasterizer;

  @export("newTrueTypeRasterizer")
  static func newTrueTypeRasterizerFromFile(
      filename: String,
      size: int = 12,
      hinting: enums.HintingMode = enums.HintingMode.Normal,
      dpi_scale: float? = none): Rasterizer;

  static func newBMFontRasterizer(
      image_data: image.ImageData,
      glyphs: String,
      dpi_scale: float = 1.0): Rasterizer;

  @export("newBMFontRasterizer")
  static func newBMFontRasterizerFromFile(
      filename: String,
      glyphs: String,
      dpi_scale: float = 1.0): Rasterizer;

  static func newImageRasterizer(
      image_data: image.ImageData,
      glyphs: String,
      extra_spacing: int = 0,
      dpi_scale: float = 1.0): Rasterizer;

  static func newGlyphData(rasterizer: Rasterizer, glyph: String): GlyphData;

  @export("newGlyphData")
  static func newGlyphDataByCode(rasterizer: Rasterizer,
                                 codepoint: int): GlyphData;
}
