import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SCRIPT = Path(__file__).with_name("prepare.py")
PICKS = '["resource", "interface.json", "run.sh"]'
EXCLUDES = '["*model/ocr/**"]'
PICKED = {
    "resource/", "resource/model/", "resource/model/ocr/", "resource/中文/", "resource/中文/b.txt",
    "interface.json", "run.sh",
}


class PrepareTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def fixture(self, name):
        base = self.root / name
        for file in ("resource/model/ocr/a.onnx", "resource/中文/b.txt",
                     "interface.json", "run.sh", "other.txt"):
            (base / file).parent.mkdir(parents=True, exist_ok=True)
            (base / file).write_text(file, encoding="utf-8")
        (base / "run.sh").chmod(0o755)
        return base

    def run_prepare(self, ok=True, cwd=".", **inputs):
        output = self.root / "github_output"
        output.unlink(missing_ok=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("INPUT_")}
        env.update(PYTHONUTF8="1", PYTHONUNBUFFERED="1", GITHUB_OUTPUT=str(output))
        env.update(INPUT_RID="demo", INPUT_OS="win", INPUT_ARCH="x64")
        env.update({f"INPUT_{k}": v for k, v in inputs.items()})
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT)], cwd=self.root / cwd, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace",
        )
        self.assertEqual(result.returncode == 0, ok, result.stdout)
        if not ok:
            return result.stdout
        lines = output.read_text(encoding="utf-8").splitlines()
        return dict(line.split("=", 1) for line in lines)

    def assert_package(self, outputs, expected):
        self.assertTrue(Path(outputs["filename"]).is_absolute(), outputs)
        self.assertNotIn("..", Path(outputs["filename"]).parts)
        self.assertEqual(Path(outputs["filename"]).resolve(), (self.root / expected).resolve())

    def names(self, outputs):
        with zipfile.ZipFile(self.root / outputs["filename"]) as zf:
            self.assertIsNone(zf.testzip())
            if os.name != "nt" and "run.sh" in zf.namelist():
                mode = zf.getinfo("run.sh").external_attr >> 16
                self.assertEqual(mode & 0o777, 0o755)
            return set(zf.namelist())

    def test_local_pick_files(self):
        self.fixture("src")
        inputs = dict(FILETYPE="local", VERSION_NAME="v1", WORKING_DIRECTORY="src/",
                      PICK_FILES=PICKS, EXCLUDE_FILES=EXCLUDES)
        for _ in range(2):  # a rerun must not pick up the previous package
            out = self.run_prepare(**inputs)
            self.assert_package(out, "src/mirrorchyan.zip")
            self.assertEqual(self.names(out), PICKED)

    def test_local_parent_directory(self):
        self.fixture("src")
        (self.root / "work").mkdir()
        out = self.run_prepare(cwd="work", FILETYPE="local", VERSION_NAME="v1",
                               WORKING_DIRECTORY="../", PICK_FILES='["src"]')
        self.assert_package(out, "mirrorchyan.zip")
        self.assertIn("src/interface.json", self.names(out))

    def test_exclude_patterns(self):
        self.fixture("src")
        ocr = {"resource/model/ocr/", "resource/model/ocr/a.onnx"}
        for pattern, kept in (
            ("*model/ocr/**", {"resource/model/ocr/"}),
            ("resource/model/ocr/**", {"resource/model/ocr/"}),
            ("resource/model/ocr/*", set()),
            ("./resource/model/ocr/*", set()),
            ("/resource/model/ocr/*", set()),
            ("resource/model/ocr", ocr),
            ("**/a.onnx", {"resource/model/ocr/"}),
            (r"resource/model/ocr/\**", ocr),
        ):
            with self.subTest(pattern=pattern):
                out = self.run_prepare(
                    FILETYPE="local", VERSION_NAME="v1", WORKING_DIRECTORY="src/",
                    PICK_FILES=PICKS, EXCLUDE_FILES=json.dumps([pattern]))
                self.assertEqual(self.names(out), PICKED - ocr | kept)

    @unittest.skipUnless(os.name == "nt" or shutil.which("unzip"), "unzip not installed")
    def test_local_unzip_and_pick(self):
        base = self.fixture("src")
        with zipfile.ZipFile(self.root / "pkg-1.zip", "w") as zf:
            for path in base.rglob("*"):
                zf.write(path, path.relative_to(base))
        out = self.run_prepare(FILETYPE="local", VERSION_NAME="v1", FILENAME="pkg-*.zip",
                               PICK_FILES=PICKS, EXCLUDE_FILES=EXCLUDES)
        self.assert_package(out, "MirrorChyanUnzip/mirrorchyan.zip")
        self.assertEqual(self.names(out), PICKED)

    def test_local_extra_zip(self):
        self.fixture("src")
        out = self.run_prepare(FILETYPE="local", VERSION_NAME="v1", EXTRA_ZIP="true",
                               WORKING_DIRECTORY="src", FILENAME="run.*")
        self.assert_package(out, "src/run.sh.zip")
        self.assertEqual(self.names(out), {"run.sh"})

    def test_release_pick_files(self):
        base = self.fixture("downloads")
        out = self.run_prepare(FILETYPE="latest-release", RELEASE_TAG="v1",
                               DOWNLOADED_FILES=json.dumps([str(base / "x.zip")]),
                               PICK_FILES=PICKS, EXCLUDE_FILES=EXCLUDES)
        self.assert_package(out, "downloads/mirrorchyan.zip")
        self.assertEqual(self.names(out), PICKED)

    def test_release_extra_zip(self):
        base = self.fixture("downloads")
        out = self.run_prepare(FILETYPE="latest-release", RELEASE_TAG="v1", EXTRA_ZIP="true",
                               DOWNLOADED_FILES=json.dumps([str(base / "run.sh")]))
        self.assertEqual(self.names(out), {"run.sh"})

    @unittest.skipUnless(shutil.which("7z"), "7z not installed")
    def test_release_7z(self):
        base = self.fixture("src")
        archive = self.root / "downloads" / "x.7z"
        archive.parent.mkdir()
        subprocess.run(["7z", "a", str(archive), "resource", "interface.json", "run.sh"],
                       cwd=base, check=True, stdout=subprocess.DEVNULL)
        out = self.run_prepare(FILETYPE="latest-release", RELEASE_TAG="v1", P7ZIP="true",
                               DOWNLOADED_FILES=json.dumps([str(archive)]),
                               EXCLUDE_FILES=EXCLUDES)
        self.assert_package(out, "downloads/un7z/mirrorchyan.zip")
        self.assertEqual(self.names(out), PICKED)

    def test_outputs(self):
        for version, channel in (("v1", "stable"), ("v1-alpha.1", "alpha"),
                                 ("v1-beta.1", "beta"), ("v1-rc.1", "beta")):
            with self.subTest(version=version):
                out = self.run_prepare(FILETYPE="local", VERSION_NAME=version,
                                       FILENAME="dist/a.zip")
                self.assertEqual(out["channel"], channel)
                self.assert_package(out, "dist/a.zip")
        out = self.run_prepare(FILETYPE="local", VERSION_NAME="2026-01-01 10:00 杂鱼",
                               FILENAME="a.zip", CHANNEL="beta")
        self.assertEqual(out["artifact_name"],
                         "MirrorChyan-demo-2026-01-01+10_00+杂鱼-win-x64-beta")

    def test_errors(self):
        for message, inputs in (
            ("Unknown filetype", dict(FILETYPE="foo")),
            ("not valid JSON", dict(FILETYPE="local", PICK_FILES="[a")),
            ("nothing to zip", dict(FILETYPE="local", PICK_FILES='["missing"]')),
            ("no release asset", dict(FILETYPE="latest-release")),
        ):
            with self.subTest(message=message):
                self.assertIn(message, self.run_prepare(ok=False, **inputs))


if __name__ == "__main__":
    unittest.main()
