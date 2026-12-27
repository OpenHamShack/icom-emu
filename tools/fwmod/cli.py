"""fwmod: build a firmware update file from your own stock one.

    tools/fwmod/fwmod build --stock private/ic7300/7300_142.dat \\
        --logo me.png --region eur --labels labels.toml --loader \\
        -o private/ic7300/patched/7300_142-mine.dat
    tools/fwmod/fwmod verify private/ic7300/patched/7300_142-mine.dat --stock ...
    tools/fwmod/fwmod stock --stock private/ic7300/7300_142.dat -o private/.../7300_142.dat
    tools/fwmod/fwmod build --repack --stock private/ic705/705E140.dat -o scratch/repack.dat
    tools/fwmod/fwmod recipe region --stock ... --region usa -o region-usa.json
    tools/fwmod/fwmod inspect --stock ...
    tools/fwmod/fwmod profile private/ic7300/versions/7300_141.dat -o tools/fwmod/profiles/

build writes the .dat, a manifest (.json: stock identity, recipes, every changed range, the
budget) and a diff (.diff) beside it; --save-recipes also keeps the generated recipes. The
recipes are applied in a fixed order: region, gc-tx, labels, logo, loader, then each
--recipe as given. Output firmware may only be written under private/ or scratch/ of this
repository, or outside it: Icom's bytes never go anywhere git could pick them up.

docs/FWMOD-SPEC.md is the format; docs/FWMOD.md how to use it.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path

from . import engine
from .engine import Build, RecipeError, identify, load_recipe, recipe_bytes

REPO = Path(__file__).resolve().parents[2]
ALLOWED_IN_REPO = ("private", "scratch")


def _guard_output(path: Path) -> None:
    p = path.resolve()
    try:
        rel = p.relative_to(REPO.resolve())
    except ValueError:
        return
    if not rel.parts or rel.parts[0] not in ALLOWED_IN_REPO:
        raise RecipeError(f"{path} is inside the repository; firmware output goes "
                          "under private/ or scratch/, or outside it", "E_OUTPUT_PATH")


def _guard_repack_output(path: Path) -> None:
    # Repack artifacts (including sidecars) must stay in the ignored firmware roots.
    p = path.resolve()
    if not any(p.is_relative_to((REPO / root).resolve()) for root in ALLOWED_IN_REPO):
        raise RecipeError('repack output must be under repository private/ or scratch/',
                          'E_OUTPUT_PATH')


def _tables(body: bytes, prof) -> dict:
    from .tables import require_feature
    return require_feature(prof.identity.as_json(), 'labels')


def read_labels(path: Path) -> tuple[list[tuple[str, str]], bool]:
    """labels.toml / .json: a [rename] table of "stock text" = "new text", in order, and
    optionally allow_tx_related = true."""
    raw = path.read_bytes()
    j = json.loads(raw) if path.suffix == ".json" else tomllib.loads(raw.decode())
    ren = j.get("rename")
    if not isinstance(ren, dict) or not ren:
        raise RecipeError(f"{path}: needs a [rename] table of \"old\" = \"new\"")
    return [(str(k), str(v)) for k, v in ren.items()], bool(j.get("allow_tx_related", False))


def image_rgba(path: Path) -> tuple[int, int, bytes]:
    """The front end's one non-normative step: decode an image file to RGBA8."""
    from PIL import Image
    img = Image.open(path).convert("RGBA")
    return img.width, img.height, img.tobytes()


def generate(args, stock: bytes, b: Build) -> list[engine.Recipe]:
    """The recipes the build options ask for, generated against this stock file."""
    ident = b.identity.as_json()
    out = []

    def add(feature, params):
        j = b.codec.generate(feature, stock, b.image, b.profile, ident, params, args.stock)
        out.append(load_recipe(recipe_bytes(j), source=f"generated {j['id']}"))

    if args.region:
        add('region', {'region':args.region})
    if args.gc_tx:
        add('gc-tx', {})
    if args.labels:
        renames, allow = read_labels(args.labels)
        add('labels', {'renames':renames, 'allow_tx_related':allow or args.allow_tx_labels})
    if args.logo:
        w, h, rgba = image_rgba(args.logo)
        pos = tuple(int(v) for v in args.logo_pos.split(',')) if args.logo_pos else None
        add('logo', {'width':w, 'height':h, 'rgba':rgba, 'target_h':args.logo_height,
                     'max_w':args.logo_max_width, 'invert':args.logo_invert, 'pos':pos,
                     'keep_ring':not args.logo_no_ring, 'name':args.logo.stem.lower()[:24] or 'logo'})
    if args.loader:
        add('loader', {'sd_row':not args.no_sd_row, 'apps_tile':not args.no_apps_tile})
    for r in args.recipe or []:
        out.append(load_recipe(r))
    return out


def cmd_build(args) -> int:
    _guard_output(args.out)
    mpath = args.manifest or args.out.with_suffix(".json")
    dpath = args.diff or args.out.with_suffix(".diff")
    if args.repack:
        for path in (args.out, mpath, dpath):
            _guard_repack_output(path)
        if any((args.region, args.gc_tx, args.labels, args.logo, args.loader,
                args.recipe, args.save_recipes)):
            raise RecipeError('--repack cannot be combined with recipes or feature options',
                              'E_PARAMETER')
        if len({p.resolve() for p in (args.out, mpath, dpath)}) != 3:
            raise RecipeError('firmware, manifest and diff paths must be distinct', 'E_PARAMETER')
        if args.stock.resolve() in {p.resolve() for p in (args.out, mpath, dpath)}:
            raise RecipeError('repack must not overwrite its stock input', 'E_PARAMETER')
    stock = args.stock.read_bytes()
    b = Build(stock, allow_restricted=args.allow_restricted)
    recipes = generate(args, stock, b)
    if not recipes and not args.repack:
        raise RecipeError("nothing to build: give at least one recipe or option")
    for r in recipes:
        for w in r.data["warnings"]:
            print(f"WARNING [{r.id}] {w}", file=sys.stderr)
        b.apply(r)
    out, manifest = b.seal()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(out)
    mpath.parent.mkdir(parents=True, exist_ok=True)
    dpath.parent.mkdir(parents=True, exist_ok=True)
    mpath.write_text(json.dumps(manifest, indent=2) + "\n")
    dpath.write_text(b.diff_text())
    if args.save_recipes:
        args.save_recipes.mkdir(parents=True, exist_ok=True)
        for r in recipes:
            (args.save_recipes / f"{r.id}.json").write_bytes(recipe_bytes(r.data))
    bud = manifest["budget"]
    print(f"wrote {args.out} ({len(out)} bytes, MD5 {manifest['output']['container_md5']})")
    print(f"  recipes: {', '.join(r.id for r in recipes) or 'none (stock repack)'}")
    print(f"  {len(manifest['changes'])} changed ranges; manifest {mpath}, diff {dpath}")
    if 'body_slot' in bud and 'end' in bud.get('body_ram', {}):
        print(f"  body slot {bud['body_slot']['used']}/{bud['body_slot']['capacity']} bytes "
              f"compressed; body RAM to {bud['body_ram']['end']}")
    else:
        for name, value in bud.items():
            if isinstance(value, dict) and 'used' in value and 'capacity' in value:
                print(f"  {name}: {value['used']}/{value['capacity']} bytes")
    for rid, r in bud["regions"].items():
        if r["used"]:
            print(f"  region {rid}: {r['used']}/{r['size']} bytes")
    return 0


def cmd_recipe(args) -> int:
    stock = args.stock.read_bytes()
    b = Build(stock, allow_restricted=True)
    ns = argparse.Namespace(region=None, gc_tx=False, labels=None, logo=None, loader=False,
                            recipe=None, allow_tx_labels=args.allow_tx_labels,
                            logo_height=args.logo_height, logo_max_width=args.logo_max_width,
                            logo_invert=args.logo_invert, logo_pos=args.logo_pos,
                            logo_no_ring=args.logo_no_ring, no_sd_row=args.no_sd_row,
                            no_apps_tile=args.no_apps_tile, stock=args.stock)
    if args.kind == "region":
        if not args.region: raise RecipeError("recipe region needs --region", "E_PARAMETER")
        ns.region = args.region
    elif args.kind == "gc-tx":
        ns.gc_tx = True
    elif args.kind == "labels":
        if not args.labels: raise RecipeError("recipe labels needs --labels", "E_PARAMETER")
        ns.labels = args.labels
    elif args.kind == "logo":
        if not args.logo: raise RecipeError("recipe logo needs --logo", "E_PARAMETER")
        ns.logo = args.logo
    elif args.kind == "loader":
        ns.loader = True
    (r,) = generate(ns, stock, b)
    data = recipe_bytes(r.data)
    if args.out:
        args.out.write_bytes(data)
        print(f"wrote {args.out} ({r.id}, MD5 {engine.md5(data)})")
    else:
        sys.stdout.write(data.decode())
    return 0


def cmd_stock(args) -> int:
    _guard_output(args.out)
    stock = args.stock.read_bytes()
    out = engine.stock_copy(stock)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(out)
    ident = identify(stock)
    print(f"wrote {args.out}: stock {ident.model} {ident.version}, untouched "
          f"(MD5 {ident.container_md5})")
    return 0


def cmd_inspect(args) -> int:
    stock = args.stock.read_bytes()
    ident = identify(stock)
    print(f"{ident.model} {ident.version}, MD5 {ident.container_md5}, {len(stock)} bytes")
    prof = engine.find_profile(ident.container_md5)
    if not prof:
        print("no fwmod profile: not a stock release fwmod knows")
        return 1
    b = Build(stock, prof, allow_restricted=True)
    print(f"profile {prof.path.name}")
    for r in prof.regions.values():
        print(f"  region {r.id:16s} {r.space:5s} {r.start:#010x}-{r.end:#010x} "
              f"{r.end - r.start:6d} bytes ({r.kind})")
    for name, status in engine.capabilities(stock).items():
        detail = 'supported' if status['status'] == 'available' else f"not supported ({status['code']}: {status['reason']})"
        print(f"  {name}: {detail}")
    return 0


def cmd_capabilities(args):
    print(json.dumps(engine.capabilities(args.stock.read_bytes()), indent=2))
    return 0


def cmd_profile(args) -> int:
    from .radios import get_codec
    for p in args.files:
        stock = p.read_bytes()
        codec = get_codec(stock=stock)
        if not hasattr(codec, 'profile'):
            raise RecipeError('this codec has no profile discovery tool', 'E_NO_TABLE')
        j = codec.profile(stock)
        data = json.dumps(j, indent=2) + "\n"
        if args.out:
            dest = args.out / f"{j['firmware']['model'].removeprefix('IC-').lower()}-{j['firmware']['version']}.json"
            dest.write_text(data)
            print(f"wrote {dest}")
        else:
            sys.stdout.write(data)
    return 0


def cmd_verify(args) -> int:
    from .radios import get_codec
    codec = get_codec(stock=args.stock.read_bytes())
    if not hasattr(codec, 'emulator_check'):
        raise RecipeError('this codec has no emulator verification tool', 'E_NO_TABLE')
    return codec.emulator_check(args)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fwmod", description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def options(p):
        p.add_argument("--stock", type=Path, required=True, help="your stock firmware .dat")
        p.add_argument("--region", help="band plan: usa jap eur itr esp tpe kor exp")
        p.add_argument("--labels", type=Path, help="labels.toml or .json ([rename] table)")
        p.add_argument("--allow-tx-labels", action="store_true",
                       help="allow renaming transmit/safety-related items")
        p.add_argument("--logo", type=Path, help="an image for the boot logo")
        p.add_argument("--logo-height", type=int, default=44)
        p.add_argument("--logo-max-width", type=int, default=440)
        p.add_argument("--logo-invert", action="store_true", help="dark logo, light background")
        p.add_argument("--logo-pos", help="X,Y of the logo's top-left (default: centred)")
        p.add_argument("--logo-no-ring", action="store_true", help="remove the red ring")
        p.add_argument("--no-sd-row", action="store_true", help="loader: no SD Card row")
        p.add_argument("--no-apps-tile", action="store_true", help="loader: no APPS tile")

    p = sub.add_parser("build", help="apply recipes to a stock file")
    options(p)
    p.add_argument("--gc-tx", action="store_true", help="general-coverage TX (restricted)")
    p.add_argument("--allow-restricted", action="store_true",
                   help="the operator has acknowledged a restricted recipe's warning")
    p.add_argument("--loader", action="store_true", help="install the homebrew app loader")
    p.add_argument("--recipe", type=Path, action="append", help="a recipe file")
    p.add_argument("--repack", action="store_true",
                   help="encode stock without recipes; output under private/ or scratch/")
    p.add_argument("-o", "--out", type=Path, required=True)
    p.add_argument("--manifest", type=Path)
    p.add_argument("--diff", type=Path)
    p.add_argument("--save-recipes", type=Path)
    p.set_defaults(fn=cmd_build)

    p = sub.add_parser("recipe", help="generate one recipe")
    p.add_argument("kind", choices=("region", "gc-tx", "labels", "logo", "loader"))
    options(p)
    p.add_argument("-o", "--out", type=Path)
    p.set_defaults(fn=cmd_recipe)

    p = sub.add_parser("stock", help="the stock file, checked and untouched (revert)")
    p.add_argument("--stock", type=Path, required=True)
    p.add_argument("-o", "--out", type=Path, required=True)
    p.set_defaults(fn=cmd_stock)

    p = sub.add_parser("inspect", help="identity, profile, supported recipes")
    p.add_argument("--stock", type=Path, required=True)
    p.set_defaults(fn=cmd_inspect)

    p = sub.add_parser("capabilities", help="machine-readable feature availability")
    p.add_argument("--stock", type=Path, required=True)
    p.set_defaults(fn=cmd_capabilities)

    p = sub.add_parser("profile", help="make a firmware profile")
    p.add_argument("files", type=Path, nargs="+")
    p.add_argument("-o", "--out", type=Path)
    p.set_defaults(fn=cmd_profile)

    p = sub.add_parser("verify", help="boot a build in the emulator and check it")
    p.add_argument("dat", type=Path)
    p.add_argument("--stock", type=Path, required=True)
    p.add_argument("--manifest", type=Path)
    p.add_argument("--out", type=Path, help="screens and logs (default $RUNNER_OUT)")
    p.add_argument("--board", default="eur", help="the emulated radio's market version")
    p.add_argument("--sd-update", action="store_true",
                   help="also rehearse installing it with the radio's own SD-card update")
    p.set_defaults(fn=cmd_verify)

    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except RecipeError as e:
        print(f"refused [{e.code}]: {e}", file=sys.stderr)
        return 1
