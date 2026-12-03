import sys
from applications.SPADRA.modeller import sgeo_io
from applications.SPADRA.modeller.examples import sunflower as SF

path = sys.argv[1]
bad = []
for h in (500.0, 1000.0, 2000.0):
    S = SF.build(h)
    top = SF.height_of(S)
    print("Height %6.0f mm -> top %.4f mm, %d petals, stem diameter %.1f mm" % (h, top, 2 * int(next(p["value"] for p in S.run("params", {})["result"]["parameters"] if p["name"] == "PetalsPerRow")), 2 * h / 45))
    if abs(top - h) > h * 1e-4:
        bad.append("height at %g is %g" % (h, top))
    for bid, b in S.model.d["bodies"].items():
        rep = S.state.reports[bid]
        if rep["class"] != "closed_solid" or rep["self_intersections"] != 0:
            bad.append("%s at %g: %s, self-intersections %s" % (b["name"], h, rep["class"], rep["self_intersections"]))
S = SF.build(1000.0)
floating = [r for r in SF.attachment_report(S) if not r["attached"]]
print("floating pieces at 1000 mm:", len(floating))
if floating:
    bad.append("%d floating pieces" % len(floating))
sgeo_io.save(S, path, overwrite=True)
S2, info = sgeo_io.open_file(path)
print("reopened:", info["kind"], "warnings:", info["warnings"], "height:", round(SF.height_of(S2), 3))
if info["kind"] != "modeller" or abs(SF.height_of(S2) - 1000.0) > 0.1:
    bad.append("the saved file does not reopen as the same sunflower")
colours = {o["material"]: o["colour"] for o in S2.run("scene", {})["result"]["objects"] if o["material"]}
print("material colours:", colours)
if len(colours) != 5:
    bad.append("expected 5 material colours, found %d" % len(colours))
S2.run("set_param", {"key": "Height", "value": 1500.0})
print("Height 1500 ->", round(SF.height_of(S2), 3))
if abs(SF.height_of(S2) - 1500.0) > 0.2:
    bad.append("changing Height to 1500 gives %g" % SF.height_of(S2))
for line in bad:
    print("PROBLEM:", line)
sys.exit(1 if bad else 0)
