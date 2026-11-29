# DeepDoc scan GPU

The unified PDF service accepts `ocr_backend="deepdoc-scan-gpu"` with a
positive `max_gpu_calls`. The CLI exposes the same controls. With
`ocr_backend="auto"`, a positive GPU budget gives the registered scan GPU
backend priority when its runtime can be created. The default GPU budget is
zero. The PDF router still decides whether the page or region needs OCR.

Each job reuses an offline Docker session. PP-DocLayoutV3 finds table and
formula regions, YOLOv8-MFD adds inline and display formula candidates, and
PP-FormulaNet plus-M reads the crops on GPU. Near-identical boxes share one
crop. Materially different crop edges are retained as alternatives. The
worker caps FormulaNet at 48 crops per acquisition and retains coordinates
for candidates beyond the cap. A GPU budget unit covers one acquisition
frame. The worker uses batch size 1.

BookRAG supplies `det.onnx`, `rec.onnx`, and `tsr.onnx` on CPU. EasyOCR
`latin_g2` in greedy mode reads prose and table labels. Two readers must
agree on numeric table content before the table can enter normal publication.
Formula proposals, uncertain inline-math lines, and numeric disagreements
are withheld from retrieval. Raw readings, coordinate boxes, and the exact
frame are kept in `ocr_raw`. The report lists pages with withheld GPU regions
in `scan_gpu_review_pages`. Formula syntax checks do not attest correctness.

## Runtime setup

Build from `services/rag` in a shell with Docker GPU support.

```powershell
docker build -f Dockerfile.phase4-models --target scan-gpu -t lumi-rag-scan:gpu .
$env:DEEPDOC_SCAN_GPU_IMAGE = 'lumi-rag-scan:gpu'
$env:DEEPDOC_ONNX_ROOT = 'D:\app\rag\bookrag-ragflow-base'
```

The image provides the libraries. Populate the model volumes once with the
following PowerShell commands. Inference mounts these volumes read-only.

```powershell
@'
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlretrieve
from zipfile import ZipFile

from paddleocr import FormulaRecognition, LayoutDetection

root = Path("/models")
yolo = root / "yolo_v8_ft.pt"
sha256 = "41029d5abb9b0b6df825ecaf8adf9151762ea0688ac0fc4ea0ea34ab9a5808fc"
with TemporaryDirectory() as tmp:
    checkpoint = Path(tmp) / "yolo_v8_ft.pt"
    urlretrieve("https://huggingface.co/opendatalab/PDF-Extract-Kit-1.0/resolve/main/models/MFD/YOLO/yolo_v8_ft.pt", checkpoint)
    with checkpoint.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != sha256:
            raise ValueError("YOLO checkpoint hash mismatch")
    import shutil

    shutil.copyfile(checkpoint, yolo)
    archive = Path(tmp) / "latin_g2.zip"
    urlretrieve("https://github.com/JaidedAI/EasyOCR/releases/download/v1.3/latin_g2.zip", archive)
    with ZipFile(archive) as bundle:
        model = bundle.read("latin_g2.pth")
    if hashlib.md5(model).hexdigest() != "469869130aad1a34e8f9086f4262bc59":
        raise ValueError("EasyOCR checkpoint hash mismatch")
    target = root / "easyocr" / "latin_g2.pth"
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(model)

LayoutDetection(model_name="PP-DocLayoutV3", device="cpu")
FormulaRecognition(model_name="PP-FormulaNet_plus-M", device="cpu")
'@ | docker run --rm -i --mount type=volume,source=deepdoc-scan-models,target=/models --mount type=volume,source=deepdoc-paddle-models,target=/root/.paddlex --entrypoint python lumi-rag-scan:gpu -
```

Put Poppler `pdftotext` on PATH or set `PDFTOTEXT_EXECUTABLE`. Run a scoped
verification from `services/rag`.

```powershell
python -m idp.pdf.service $pdf --out $out --pages 43,83,87,100 --canonical-version 2 --ocr-backend deepdoc-scan-gpu --max-gpu-calls 16 --timeout-seconds 900
```

For a queued job, pass `ocr_backend` and `max_gpu_calls` through the existing
profile limits. The worker host requires the same model volumes, Docker
runtime, and BookRAG checkout.
