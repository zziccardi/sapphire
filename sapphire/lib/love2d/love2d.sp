// Sapphire Love2D master binding header

import lib.love2d.enums;
import lib.love2d.event;
import lib.love2d.graphics;
import lib.love2d.joystick;
import lib.love2d.keyboard;
import lib.love2d.mouse;
import lib.love2d.timer;

// Usage: `@extern var love: love2d.LoveEngine;`
export { LoveEngine }

struct LoveEngine {
  var event: event.Event;
  var graphics: graphics.Graphics;
  var joystick: joystick.JoystickModule;
  var keyboard: keyboard.Keyboard;
  var mouse: mouse.Mouse;
  var timer: timer.Timer;
}
