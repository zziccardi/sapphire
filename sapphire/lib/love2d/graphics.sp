// Sapphire Love2D bindings -- graphics subsystem

import lib.love2d.enums;
import lib.love2d.font;
import lib.love2d.image;
import lib.love2d.math;

export {
  Canvas,
  Color,
  Font,
  Graphics,
  GraphicsStats,
  Image,
  Mesh,
  ParticleSystem,
  Quad,
  Shader,
  SpriteBatch,
  Text,
}

// RGBA color record (0.0 to 1.0 components).
struct Color {
  var r: float;
  var g: float;
  var b: float;
  var a: float = 1.0;
}

// Rendering statistics table returned by love.graphics.getStats.
struct GraphicsStats {
  var drawcalls: int = 0;
  var canvasswitches: int = 0;
  var texturememory: int = 0;
  var images: int = 0;
  var canvases: int = 0;
  var fonts: int = 0;
  var shaderswitches: int = 0;
  var drawcallsbatched: int = 0;
}

// Drawable GPU image texture handle.
@extern
trait Image {
  func getWidth(): float;
  func getHeight(): float;
  func getDimensions(): float, float;
  func setFilter(min: enums.FilterMode, mag: enums.FilterMode);
  func getFilter(): enums.FilterMode, enums.FilterMode, float;
  func setWrap(horiz: enums.WrapMode, vert: enums.WrapMode? = none);
  func getWrap(): enums.WrapMode, enums.WrapMode;
  func getDPIScale(): float;
  func release(): bool;
}

// Off-screen render target texture handle.
@extern
trait Canvas {
  func getWidth(): float;
  func getHeight(): float;
  func getDimensions(): float, float;
  func setFilter(min: enums.FilterMode, mag: enums.FilterMode);
  func getFilter(): enums.FilterMode, enums.FilterMode, float;
  func setWrap(horiz: enums.WrapMode, vert: enums.WrapMode? = none);
  func getWrap(): enums.WrapMode, enums.WrapMode;
  func getDPIScale(): float;
  func newImageData(): image.ImageData;
  func release(): bool;
}

// Rasterized font handle.
@extern
trait Font {
  func getHeight(): float;
  func getWidth(text: String): float;
  func getAscent(): float;
  func getBaseline(): float;
  func getDescent(): float;
  func getDPIScale(): float;
  func getLineHeight(): float;
  func setLineHeight(height: float);
  func getFilter(): enums.FilterMode, enums.FilterMode, float;
  func setFilter(min: enums.FilterMode, mag: enums.FilterMode);
  func getWrap(text: String, wrap_limit: float): float, [String];
  func hasGlyphs(text: String): bool;
  func setFallbacks(fallback: Font);
  func release(): bool;
}

// Texture sub-rectangle handle for sprite sheets.
@extern
trait Quad {
  func getViewport(): float, float, float, float;
  func setViewport(x: float, y: float, w: float, h: float);
  func getTextureDimensions(): float, float;
  func release(): bool;
}

// GLSL pixel/vertex shader program handle.
@extern
trait Shader {
  func getWarnings(): String;
  func hasUniform(name: String): bool;

  @export("send")
  func sendFloat(name: String, value: float);

  @export("send")
  func sendInt(name: String, value: int);

  @export("send")
  func sendBool(name: String, value: bool);

  @export("send")
  func sendFloats(name: String, value: [float]);

  @export("send")
  func sendMatrix(name: String, value: [[float]]);

  @export("send")
  func sendImage(name: String, image: Image);

  @export("send")
  func sendCanvas(name: String, canvas: Canvas);

  func sendColor(name: String, value: [float]);
  func release(): bool;
}

// Batched sprite renderer using a single shared texture.
@extern
trait SpriteBatch {
  func add(x: float = 0.0, y: float = 0.0, r: float = 0.0,
           sx: float = 1.0, sy: float = 1.0,
           ox: float = 0.0, oy: float = 0.0,
           kx: float = 0.0, ky: float = 0.0): int;

  @export("add")
  func addQuad(quad: Quad, x: float = 0.0, y: float = 0.0, r: float = 0.0,
               sx: float = 1.0, sy: float = 1.0,
               ox: float = 0.0, oy: float = 0.0,
               kx: float = 0.0, ky: float = 0.0): int;

  func set(sprite_index: int, x: float = 0.0, y: float = 0.0, r: float = 0.0,
           sx: float = 1.0, sy: float = 1.0,
           ox: float = 0.0, oy: float = 0.0,
           kx: float = 0.0, ky: float = 0.0);

  @export("set")
  func setQuad(sprite_index: int, quad: Quad, x: float = 0.0, y: float = 0.0,
               r: float = 0.0, sx: float = 1.0, sy: float = 1.0,
               ox: float = 0.0, oy: float = 0.0,
               kx: float = 0.0, ky: float = 0.0);

  func clear();
  func flush();
  func getBufferSize(): int;
  func getCount(): int;
  func getColor(): float?, float?, float?, float?;
  func setColor(r: float = 1.0, g: float = 1.0, b: float = 1.0,
                a: float = 1.0);

  @export("setColor")
  func clearColor();

  func getTexture(): Image;
  func setTexture(texture: Image);

  @export("setTexture")
  func setCanvasTexture(texture: Canvas);

  func setDrawRange(start: int, count: int);

  @export("setDrawRange")
  func clearDrawRange();

  func release(): bool;
}

// Custom vertex-buffer polygon mesh handle.
@extern
trait Mesh {
  func flush();
  func getDrawMode(): enums.MeshDrawMode;
  func setDrawMode(mode: enums.MeshDrawMode);
  func getDrawRange(): int?, int?;
  func setDrawRange(min: int, max: int);

  @export("setDrawRange")
  func clearDrawRange();

  func getTexture(): Image?;
  func setTexture(texture: Image? = none);

  @export("setTexture")
  func setCanvasTexture(texture: Canvas);

  func getVertexCount(): int;
  func getVertexMap(): [int]?;
  func setVertexMap(map: [int]);
  func setVertex(index: int, x: float, y: float, u: float = 0.0,
                 v: float = 0.0, r: float = 1.0, g: float = 1.0,
                 b: float = 1.0, a: float = 1.0);
  func setVertices(vertices: [[float]], start_vertex: int = 1);
  func setAttributeEnabled(name: String, enable: bool);
  func isAttributeEnabled(name: String): bool;
  func release(): bool;
}

// 2D GPU-friendly particle emitter handle.
@extern
trait ParticleSystem {
  func emit(num_particles: int);
  func start();
  func pause();
  func stop();
  func reset();
  func update(dt: float);
  func isActive(): bool;
  func isPaused(): bool;
  func isStopped(): bool;
  func getCount(): int;
  func getBufferSize(): int;
  func setBufferSize(size: int);

  func getEmissionRate(): float;
  func setEmissionRate(rate: float);
  func getEmitterLifetime(): float;
  func setEmitterLifetime(life: float);
  func getParticleLifetime(): float, float;
  func setParticleLifetime(min: float, max: float? = none);

  func getPosition(): float, float;
  func setPosition(x: float, y: float);
  func moveTo(x: float, y: float);
  func getDirection(): float;
  func setDirection(direction: float);
  func getSpread(): float;
  func setSpread(spread: float);
  func getSpeed(): float, float;
  func setSpeed(min: float, max: float? = none);

  func getLinearAcceleration(): float, float, float, float;
  func setLinearAcceleration(xmin: float, ymin: float,
                             xmax: float? = none, ymax: float? = none);
  func getLinearDamping(): float, float;
  func setLinearDamping(min: float, max: float? = none);
  func getRadialAcceleration(): float, float;
  func setRadialAcceleration(min: float, max: float? = none);
  func getTangentialAcceleration(): float, float;
  func setTangentialAcceleration(min: float, max: float? = none);

  func getRotation(): float, float;
  func setRotation(min: float, max: float? = none);
  func getSpin(): float, float;
  func setSpin(min: float, max: float? = none);
  func getSpinVariation(): float;
  func setSpinVariation(variation: float);
  func getSizeVariation(): float;
  func setSizeVariation(variation: float);
  func setSizes(size1: float, size2: float? = none,
                size3: float? = none, size4: float? = none);
  func setColors(r1: float, g1: float, b1: float, a1: float,
                 r2: float? = none, g2: float? = none,
                 b2: float? = none, a2: float? = none);
  func setEmissionArea(distribution: enums.AreaSpreadDistribution,
                       dx: float, dy: float, angle: float = 0.0,
                       direction_relative_to_center: bool = false);
  func getInsertMode(): enums.ParticleInsertMode;
  func setInsertMode(mode: enums.ParticleInsertMode);
  func getOffset(): float, float;
  func setOffset(x: float, y: float);
  func setQuads(quads: [Quad]);
  func getTexture(): Image;
  func setTexture(texture: Image);

  @export("setTexture")
  func setCanvasTexture(texture: Canvas);

  func isRelativeRotation(): bool;
  func setRelativeRotation(enable: bool);

  @export("clone")
  func cloneParticleSystem(): ParticleSystem;

  func release(): bool;
}

// Pre-batched drawable text object handle.
@extern
trait Text {
  func add(text: String, x: float = 0.0, y: float = 0.0, angle: float = 0.0,
           sx: float = 1.0, sy: float = 1.0,
           ox: float = 0.0, oy: float = 0.0,
           kx: float = 0.0, ky: float = 0.0): int;
  func addf(text: String, wrap_limit: float, align: enums.AlignMode,
            x: float = 0.0, y: float = 0.0, angle: float = 0.0,
            sx: float = 1.0, sy: float = 1.0,
            ox: float = 0.0, oy: float = 0.0,
            kx: float = 0.0, ky: float = 0.0): int;
  func set(text: String);
  func setf(text: String, wrap_limit: float, align: enums.AlignMode);
  func clear();
  func getDimensions(index: int? = none): int, int;
  func getWidth(index: int? = none): int;
  func getHeight(index: int? = none): int;
  func getFont(): Font;
  func setFont(font: Font);
  func release(): bool;
}

// Love2D 2D graphics rendering subsystem interface (love.graphics).
@extern
trait Graphics {
  static func clear(r: float = 0.0, g: float = 0.0, b: float = 0.0,
                    a: float = 1.0);
  static func getBackgroundColor(): float, float, float, float;
  static func setBackgroundColor(r: float, g: float, b: float, a: float = 1.0);
  static func present();
  static func reset();

  // Drawable rendering (@export("draw") overloads)
  @export("draw")
  static func drawImage(image: Image, quad: Quad,
                        x: float = 0.0, y: float = 0.0, r: float = 0.0,
                        sx: float = 1.0, sy: float = 1.0);

  @export("draw")
  static func drawImageAt(image: Image,
                          x: float = 0.0, y: float = 0.0, r: float = 0.0,
                          sx: float = 1.0, sy: float = 1.0);

  @export("draw")
  static func drawImageTransform(image: Image, transform: math.Transform);

  @export("draw")
  static func drawImageQuadTransform(image: Image, quad: Quad,
                                     transform: math.Transform);

  @export("draw")
  static func drawCanvas(canvas: Canvas, quad: Quad,
                         x: float = 0.0, y: float = 0.0, r: float = 0.0,
                         sx: float = 1.0, sy: float = 1.0);

  @export("draw")
  static func drawCanvasAt(canvas: Canvas,
                           x: float = 0.0, y: float = 0.0, r: float = 0.0,
                           sx: float = 1.0, sy: float = 1.0);

  @export("draw")
  static func drawCanvasTransform(canvas: Canvas, transform: math.Transform);

  @export("draw")
  static func drawSpriteBatch(batch: SpriteBatch,
                              x: float = 0.0, y: float = 0.0, r: float = 0.0,
                              sx: float = 1.0, sy: float = 1.0,
                              ox: float = 0.0, oy: float = 0.0,
                              kx: float = 0.0, ky: float = 0.0);

  @export("draw")
  static func drawMesh(mesh: Mesh,
                       x: float = 0.0, y: float = 0.0, r: float = 0.0,
                       sx: float = 1.0, sy: float = 1.0,
                       ox: float = 0.0, oy: float = 0.0,
                       kx: float = 0.0, ky: float = 0.0);

  @export("draw")
  static func drawParticleSystem(ps: ParticleSystem,
                                 x: float = 0.0, y: float = 0.0,
                                 r: float = 0.0, sx: float = 1.0,
                                 sy: float = 1.0, ox: float = 0.0,
                                 oy: float = 0.0, kx: float = 0.0,
                                 ky: float = 0.0);

  @export("draw")
  static func drawText(text: Text,
                       x: float = 0.0, y: float = 0.0, r: float = 0.0,
                       sx: float = 1.0, sy: float = 1.0,
                       ox: float = 0.0, oy: float = 0.0,
                       kx: float = 0.0, ky: float = 0.0);

  // Coordinate transform stack
  static func push(stack: enums.StackType = enums.StackType.Transform);
  static func pop();
  static func origin();
  static func translate(dx: float, dy: float);
  static func rotate(angle: float);
  static func scale(sx: float, sy: float? = none);
  static func shear(kx: float, ky: float);
  static func applyTransform(transform: math.Transform);
  static func replaceTransform(transform: math.Transform);
  static func transformPoint(global_x: float, global_y: float): float, float;
  static func inverseTransformPoint(screen_x: float,
                                    screen_y: float): float, float;

  // Color, blend, scissor, stencil, and culling state
  static func getColor(): float, float, float, float;
  static func setColor(r: float, g: float, b: float, a: float = 1.0);
  static func getColorMask(): bool, bool, bool, bool;
  static func setColorMask(r: bool = true, g: bool = true,
                           b: bool = true, a: bool = true);
  static func getBlendMode(): enums.BlendMode, enums.BlendAlphaMode;
  static func setBlendMode(
      mode: enums.BlendMode,
      alpha_mode: enums.BlendAlphaMode = enums.BlendAlphaMode.AlphaMultiply);
  static func getScissor(): int?, int?, int?, int?;
  static func setScissor(x: int? = none, y: int? = none,
                         width: int? = none, height: int? = none);
  static func intersectScissor(x: int, y: int, width: int, height: int);
  static func stencil(
      stencil_function: () -> void,
      action: enums.StencilAction = enums.StencilAction.Replace,
      value: int = 1,
      keep_values: bool = false);
  static func setStencilTest(compare_mode: enums.CompareMode? = none,
                             compare_value: int? = none);
  static func getStencilTest(): enums.CompareMode, int;
  static func getMeshCullMode(): enums.CullMode;
  static func setMeshCullMode(mode: enums.CullMode);
  static func getFrontFaceWinding(): enums.VertexWinding;
  static func setFrontFaceWinding(winding: enums.VertexWinding);
  static func isWireframe(): bool;
  static func setWireframe(enable: bool);

  // Geometric primitives and line/point styles
  static func rectangle(mode: enums.DrawMode, x: float, y: float,
                        width: float, height: float);

  @export("rectangle")
  static func rectangleRounded(mode: enums.DrawMode, x: float, y: float,
                               width: float, height: float,
                               rx: float, ry: float);

  static func circle(mode: enums.DrawMode, x: float, y: float, radius: float);
  static func ellipse(mode: enums.DrawMode, x: float, y: float,
                      radius_x: float, radius_y: float,
                      segments: int? = none);
  static func arc(mode: enums.DrawMode, x: float, y: float, radius: float,
                  angle1: float, angle2: float, segments: int? = none);

  @export("arc")
  static func arcWithType(mode: enums.DrawMode, arc_type: enums.ArcMode,
                          x: float, y: float, radius: float,
                          angle1: float, angle2: float,
                          segments: int? = none);

  static func polygon(mode: enums.DrawMode, vertices: [float]);
  static func points(coords: [float]);
  static func line(x1: float, y1: float, x2: float, y2: float);

  @export("line")
  static func linePoints(points: [float]);

  static func getLineWidth(): float;
  static func setLineWidth(width: float);
  static func getLineStyle(): enums.LineStyle;
  static func setLineStyle(style: enums.LineStyle);
  static func getLineJoin(): enums.LineJoin;
  static func setLineJoin(join: enums.LineJoin);
  static func getPointSize(): float;
  static func setPointSize(size: float);

  static func print(text: String, x: float, y: float);
  static func printf(text: String, x: float, y: float, limit: float,
                     align: enums.AlignMode = enums.AlignMode.Left);

  // Resource constructors
  static func newImage(path: String): Image;

  @export("newImage")
  static func newImageFromData(image_data: image.ImageData): Image;

  @export("newImage")
  static func newImageFromCompressedData(
      compressed_data: image.CompressedImageData): Image;

  static func newCanvas(width: float? = none, height: float? = none): Canvas;
  static func newFont(path: String, size: int = 12): Font;

  @export("newFont")
  static func newFontSized(
      size: int,
      hinting: enums.HintingMode = enums.HintingMode.Normal): Font;

  @export("newFont")
  static func newFontFromRasterizer(rasterizer: font.Rasterizer): Font;

  static func newQuad(x: float, y: float, w: float, h: float,
                      sw: float, sh: float): Quad;
  static func newShader(pixel_or_vertex_code: String,
                        vertex_code: String? = none): Shader;
  static func validateShader(gles: bool, pixel_or_vertex_code: String,
                             vertex_code: String? = none): bool, String?;
  static func newSpriteBatch(
      image: Image,
      max_sprites: int = 1000,
      usage: enums.SpriteBatchUsage = enums.SpriteBatchUsage.Dynamic
  ): SpriteBatch;

  @export("newSpriteBatch")
  static func newSpriteBatchFromCanvas(
      canvas: Canvas,
      max_sprites: int = 1000,
      usage: enums.SpriteBatchUsage = enums.SpriteBatchUsage.Dynamic
  ): SpriteBatch;

  static func newMesh(
      vertices: [[float]],
      mode: enums.MeshDrawMode = enums.MeshDrawMode.Fan,
      usage: enums.SpriteBatchUsage = enums.SpriteBatchUsage.Dynamic): Mesh;

  @export("newMesh")
  static func newMeshCount(
      vertex_count: int,
      mode: enums.MeshDrawMode = enums.MeshDrawMode.Fan,
      usage: enums.SpriteBatchUsage = enums.SpriteBatchUsage.Dynamic): Mesh;

  static func newParticleSystem(image: Image,
                                buffer: int = 1000): ParticleSystem;

  @export("newParticleSystem")
  static func newParticleSystemFromCanvas(canvas: Canvas,
                                          buffer: int = 1000): ParticleSystem;

  static func newText(font: Font, text_string: String? = none): Text;

  // Active target, shader, filter, font, and viewport queries
  static func getCanvas(): Canvas?;
  static func setCanvas(canvas: Canvas? = none);
  static func getShader(): Shader?;
  static func setShader(shader: Shader? = none);
  static func getDefaultFilter(): enums.FilterMode, enums.FilterMode, float;
  static func setDefaultFilter(min_filter: enums.FilterMode,
                               mag_filter: enums.FilterMode);
  static func getFont(): Font;
  static func setFont(font: Font);

  static func getDimensions(): float, float;
  static func getWidth(): float;
  static func getHeight(): float;
  static func getPixelDimensions(): int, int;
  static func getPixelWidth(): int;
  static func getPixelHeight(): int;
  static func getDPIScale(): float;
  static func getStats(): GraphicsStats;
  static func isActive(): bool;
  static func isGammaCorrect(): bool;
}
