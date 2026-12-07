// Sapphire Love2D bindings -- joystick & gamepad subsystem

export {
  Joystick,
  JoystickModule,
}

trait Joystick {
  func getName(): String;
  func isGamepad(): bool;
}

trait JoystickModule {
  func getJoysticks(): [Joystick];
  func getJoystickCount(): int;
}
