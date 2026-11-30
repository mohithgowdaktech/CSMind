"""Build only the files the Lambda and Elastic Beanstalk runtimes need."""
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

root = Path(__file__).resolve().parents[1]
destination = root / ".build"
destination.mkdir(exist_ok=True)
for name, files in {
    "web": [*root.glob("app/**/*.py"), root / "app/workspace.html", root / "Procfile", root / "requirements.txt"],
    "lambda": [*root.glob("app/**/*.py"), *root.glob("lambdas/*.py")],
}.items():
    with ZipFile(destination / f"{name}.zip", "w", ZIP_DEFLATED) as bundle:
        for path in files:
            bundle.write(path, path.relative_to(root))
    print(destination / f"{name}.zip")
