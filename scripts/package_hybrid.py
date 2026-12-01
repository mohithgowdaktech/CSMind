"""Create Linux/Python 3.12 Lambda bundles from a Windows or Linux workstation."""
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / ".build"


def package(name, dependencies, source):
    with TemporaryDirectory() as tmp:
        target = Path(tmp)
        subprocess.run([sys.executable, "-m", "pip", "install", "--target", tmp,
                        "--platform", "manylinux2014_x86_64", "--platform", "manylinux_2_28_x86_64",
                        "--platform", "manylinux_2_34_x86_64", "--python-version", "3.12",
                        "--implementation", "cp", "--only-binary=:all:", "--no-compile", *dependencies], check=True)
        zipped = OUTPUT / f"hybrid-{name}.zip"
        with ZipFile(zipped, "w", ZIP_DEFLATED) as bundle:
            for file in target.rglob("*"):
                if file.is_file() and file.relative_to(target).parts[0] != "bin":
                    bundle.write(file, file.relative_to(target))
            for file in source:
                bundle.write(file, file.relative_to(ROOT))
        print(zipped)


def cloudshell_bundle():
    destination = OUTPUT / "csmind-hybrid.zip"
    with ZipFile(destination, "w", ZIP_DEFLATED) as bundle:
        for name in ("hybrid.yaml", "HYBRID.md", "stepfunctions/hybrid_research.json",
                     "scripts/hybrid_demo.py", ".build/hybrid-api.zip", ".build/hybrid-workers.zip",
                     ".build/hybrid-minilm.zip", "docs/model-decision.md"):
            bundle.write(ROOT / name, name)
    print(destination)


if __name__ == "__main__":
    OUTPUT.mkdir(exist_ok=True)
    from package_minilm import build
    build()
    application = list(ROOT.glob("app/**/*.py"))
    package("api", ["-r", str(ROOT / "requirements.txt"), "mangum>=0.19,<1"],
            application + [ROOT / "lambdas/http_api.py", ROOT / "app/workspace.html"])
    package("workers", ["boto3>=1.40.0,<2", "beautifulsoup4>=4.12,<5", "pypdf==7.2.0"], application + list(ROOT.glob("lambdas/*.py")))
    cloudshell_bundle()
