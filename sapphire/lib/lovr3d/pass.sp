import lib.lovr3d.enums;

export {
  Pass
}

@extern
trait Pass {
  func cube(
    x: float,
    y: float,
    z: float,
    size: float,
    angle: float,
    ax: float,
    ay: float,
    az: float,
    style: enums.DrawStyle
  );
}
