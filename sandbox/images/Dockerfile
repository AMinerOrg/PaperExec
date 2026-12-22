FROM python:3.11-slim-bookworm AS science
ENV PAPEREXEC_IMAGE_PROFILE=science PAPEREXEC_WHEELHOUSE=/opt/paperexec/wheels \
    PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 \
    MPLBACKEND=Agg HOME=/home/researcher
RUN apt-get update && apt-get install -y --no-install-recommends \
    git git-lfs ca-certificates curl wget unzip xz-utils jq poppler-utils \
    build-essential cmake pkg-config libgomp1 libopenblas0-pthread \
    && rm -rf /var/lib/apt/lists/* && useradd -m -u 10001 researcher \
    && install -d -o researcher -g researcher /workspace
WORKDIR /opt/paperexec
COPY science-v1.txt verify.py ./
RUN python -m pip download --only-binary=:all: -d wheels -r science-v1.txt \
    && python -m pip install --no-index --find-links=wheels -r science-v1.txt \
    && python -m pip check && python -m pip freeze --all > science.lock
USER researcher
WORKDIR /workspace
RUN python -I /opt/paperexec/verify.py
CMD ["sleep", "infinity"]

FROM science AS torch-cpu
USER root
ENV PAPEREXEC_IMAGE_PROFILE=torch-cpu
WORKDIR /opt/paperexec
COPY torch-cpu-v1.txt ./
RUN python -m pip download --only-binary=:all: -d wheels -c science.lock -r torch-cpu-v1.txt \
    && python -m pip install --no-index --find-links=wheels -c science.lock torch==2.16.0+cpu \
    && python -m pip check && python -m pip freeze --all > torch-cpu.lock
USER researcher
WORKDIR /workspace
RUN python -I /opt/paperexec/verify.py
