# PhotoVault -- das Image fuer den Verbund (Qdrant + API + Oberflaeche).
#
# Zwei Stufen, aus zwei gemessenen Gruenden (19.09.2026):
#
# 1. insightface kommt von PyPI als Quellpaket und kompiliert eine
#    Cython-Erweiterung -- auf python:3.11-slim ohne g++ brach der Bau ab
#    ("No such file or directory: 'g++'"). Der Compiler gehoert in die
#    Baustufe, nicht ins Image, das jeder laedt.
#    Seit der Spanne aus #30 zieht der Bau insightface 2.1, und das kommt als
#    fertiges Wheel (`py3-none-any`, CI-Lauf 29.10.2026). Ob die Baustufe
#    ohne Compiler auskommt, ist nicht gemessen; sie bleibt, solange 1.0.1 in
#    der Spanne liegt.
# 2. `pip install torch` zieht unter Linux die CUDA-Fassung samt
#    NVIDIA-Bibliotheken, rund 3 GB -- fuer die meisten Rechner Ballast.
#    Deshalb zwei Varianten (unten): `cpu` als Vorgabe, `cuda` fuer Rechner
#    mit NVIDIA-Karte, die start.bat waehlt, wenn es eine misst.
#
# Dazu, was der Code zur Laufzeit braucht und pyproject nicht nennt:
# onnxruntime in der passenden Fassung (insightface 1.0.1 und 2.1 erklaeren
# die CPU-Fassung `onnxruntime` als Abhaengigkeit, `pip show` 29.10.2026 --
# hier stand vorher, sie fehle; die cuda-Variante braucht aber
# `onnxruntime-gpu` an ihrer Stelle), ffmpeg/ffprobe fuer Videos, libgl/libglib fuer OpenCV,
# und das Extra [atlas], damit die Jobs-Seite die Karte rechnen kann.

# Python fest nach Digest (3.11.18, gebaut 05.11.2026). `3.11-slim` wandert mit
# jedem Neubau des Basisimages, auch mit einem von gestern.
ARG PYTHON_IMAGE=python:3.11-slim@sha256:07d4824036af339fa1b6ef769cc99d9c10a141769538b52b3b597c84f7a7b535
FROM ${PYTHON_IMAGE} AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential g++ \
    && rm -rf /var/lib/apt/lists/*

ENV VIRTUAL_ENV=/opt/venv
RUN python -m venv $VIRTUAL_ENV
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

WORKDIR /build
COPY pyproject.toml README.md ./

# Zwei Varianten desselben Images, gewaehlt ueber Build-Argumente:
#
#   cpu  (Vorgabe, Tag `latest`)  torch aus dem CPU-Index, onnxruntime.
#        Fuer Rechner ohne NVIDIA-Karte -- und ein Zehntel der Groesse.
#   cuda (Tag `cuda`)             torch aus dem cu130-Index, onnxruntime-gpu.
#        CUDA 13 fuer beide: onnxruntime-gpu von PyPI ist gegen CUDA 13
#        gebaut ("Require cuDNN 9.* and CUDA 13.*" mit den 12.8er-Bibliotheken
#        von torch cu128 -- gemessen), und Blackwell (RTX 50xx, sm_120)
#        kennen beide. Die nvidia-*-Pakete kommen mit torch,
#        ingest/face_embedder.py laedt sie fuer onnxruntime vor. Braucht auf
#        dem Host einen Treiber ab 580; start.bat prueft das und nimmt sonst
#        die CPU-Variante.
#
# torch *und* torchvision zusammen aus demselben Index -- getrennt passten
# sie nicht zueinander (open-clip zieht torchvision nach; eines von PyPI
# gegen das CPU-torch ergab "operator torchvision::nms does not exist").
# Dann der Rest gegen die Liste aus pyproject; die Schicht bleibt im Cache,
# solange sich pyproject nicht aendert.
ARG TORCH_INDEX=https://download.pytorch.org/whl/cpu
ARG ORT=onnxruntime
ARG ORT_INDEX=https://pypi.org/simple
# Nichts, was juenger als eine Woche ist: eine untergeschobene Paketfassung
# faellt meist in den ersten Tagen auf. `--uploaded-prior-to` gilt fuer PyPI;
# der PyTorch-Index nennt keine Zeiten, dort stehen deshalb Obergrenzen
# (cpu 2.15.0 vom 28.10.2026, cu130 2.14.1 -- die zuletzt gebauten Fassungen).
ARG MAX_PAKETALTER=P7D
RUN pip install --no-cache-dir "pip==26.3" \
    && pip install --no-cache-dir "torch<2.16" "torchvision<0.30" --index-url "$TORCH_INDEX" \
    && python -c "import tomllib; d = tomllib.load(open('pyproject.toml', 'rb')); \
        print('\n'.join(d['project']['dependencies'] + d['project']['optional-dependencies']['atlas']))" \
        > /tmp/requirements.txt \
    && pip install --no-cache-dir --uploaded-prior-to "$MAX_PAKETALTER" -r /tmp/requirements.txt \
    && pip uninstall -y onnxruntime onnxruntime-gpu \
    && pip install --no-cache-dir --uploaded-prior-to "$MAX_PAKETALTER" "$ORT" \
        --index-url "$ORT_INDEX" --extra-index-url https://pypi.org/simple
# onnxruntime kommt zuletzt und allein: eine Abhaengigkeit zieht die
# CPU-Fassung mit, und beide Pakete teilen sich ein Verzeichnis -- gemessen
# hatte das cuda-Image danach keinen CUDAExecutionProvider. ORT_INDEX bleibt
# als Schalter fuer eine andere CUDA-Generation (ORT fuehrt dafuer eigene
# Indizes), die Vorgabe ist PyPI.

# Das Projekt selbst wird nicht als Paket installiert: es laeuft aus /app
# (`uvicorn api.main:app`, Jobs als `python -m ingest...` mit /app als
# Arbeitsverzeichnis). setuptools verweigert die Flat-Layout-Erkennung bei
# mehreren Top-Level-Paketen (api, ingest, web) -- gemessen beim ersten Bau.


FROM ${PYTHON_IMAGE}

# libGL und libglib brauchen OpenCV/insightface; ohne sie scheitert der Import
# erst zur Laufzeit, nicht beim Bauen. ffmpeg fuer Poster und Frames aus Videos.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgl1 libglib2.0-0 ffmpeg curl \
    && rm -rf /var/lib/apt/lists/*

ENV VIRTUAL_ENV=/opt/venv
ENV PATH="$VIRTUAL_ENV/bin:$PATH"
COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY . .

# Modellgewichte landen hier; als Volume gemountet ueberleben sie einen Neubau.
ENV MODEL_DIR=/models
EXPOSE 8000 8001
HEALTHCHECK --interval=15s --timeout=5s --start-period=120s --retries=20 \
    CMD curl -sf http://127.0.0.1:8000/api/health || exit 1
# 8000 ist der Eingang fuer diesen Rechner, 8001 der fuers Heimnetz mit Anmeldung
# (api/heimnetz.py). Welcher erreichbar ist, entscheidet docker-compose.
CMD ["python", "-m", "api.server", "--host", "0.0.0.0", "--port", "8000", "--lan-host", "0.0.0.0", "--lan-port", "8001"]
