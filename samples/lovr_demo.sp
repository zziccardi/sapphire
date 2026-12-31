import lib.lovr3d.enums;
import lib.lovr3d.lovr3d;

@extern
var lovr: lovr3d.Lovr;

@export("lovr.draw")
func draw(pass: lovr3d.Pass) {
    pass.cube(0, 1.7, -1, 0.5, lovr.headset.getTime(), 0.0, 1.0, 0.0, enums.DrawStyle.Fill);
}
