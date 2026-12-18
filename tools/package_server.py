"""Create a Linux deployment archive from a strict list of application files."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

root = Path(__file__).resolve().parents[1]
files = [
    "compose.yaml", "Dockerfile", ".dockerignore", "requirements.txt", "SERVIDOR.md",
    "deploy/Caddyfile", "deploy/install.sh", "deploy/server.env.example", "deploy/sat.yaml",
    "config/selectors.yaml", "src/__init__.py", "src/gui/agente.html", "src/gui/login.html",
    "src/processing/__init__.py", "src/processing/models.py", "src/processing/xml_reader.py",
]
for name in ("__init__", "chat", "company", "engine", "fel", "gemini", "matching", "odoo",
             "runtime", "sat", "server", "store", "web", "worker", "uploads"):
    files.append(f"src/agent/{name}.py")
for name in ("__init__", "authentication", "browser", "downloader", "invoice_search"):
    files.append(f"src/sat/{name}.py")

if __name__ == "__main__":
    path = root/"fel-server.zip"
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        for item in files:
            content=(root/item).read_bytes().replace(b"\r\n", b"\n")
            archive.writestr(item,content)
    with ZipFile(path) as archive:
        assert archive.testzip() is None and archive.namelist()==files
        print(f"{len(files)} files · {path.stat().st_size} bytes")
