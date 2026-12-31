// Sapphire Love2D bindings -- video subsystem

import lib.love2d.filesystem;

export {
  VideoModule,
  VideoStream,
}

// Streaming Ogg Theora video decoder handle returned by love.video.
@extern
trait VideoStream {
  func getFilename(): String;
  func isPlaying(): bool;
  func pause();
  func play();
  func rewind();
  func seek(offset: float);
  func tell(): float;
  func release(): bool;
}

// Love2D video decoding subsystem interface (love.video).
@extern
trait VideoModule {
  static func newVideoStream(filename: String): VideoStream;

  @export("newVideoStream")
  static func newVideoStreamFromFile(file: filesystem.File): VideoStream;
}
