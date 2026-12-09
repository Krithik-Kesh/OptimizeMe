from pathlib import Path

root = Path(SPECPATH)
datas = [(str(root / "web"), "web"), (str(root / "example-jobs.json"), ".")]
model = root / "model.json"
if model.is_file():
    datas.append((str(model), "."))

analysis = Analysis([str(root / "server.py")], datas=datas)
archive = PYZ(analysis.pure)
executable = EXE(archive, analysis.scripts, exclude_binaries=True,
                 name="OptimizeMe", console=False)
files = COLLECT(executable, analysis.binaries, analysis.datas, name="OptimizeMe")
app = BUNDLE(files, name="OptimizeMe.app", bundle_identifier="local.optimizeme.dashboard")
