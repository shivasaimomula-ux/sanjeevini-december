# Sanjeevini application image — the full docking stack (Vina + OpenBabel + Boost)
# plus the app layer. The Anantham repo is mounted READ-ONLY at runtime, never copied
# in, so the image stays independent of the pinned commit's working tree.
FROM python:3.12-slim

# system deps for AutoDock Vina (built from source via the `vina` wheel) + OpenBabel
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      git g++ swig libboost-all-dev libopenbabel-dev openbabel \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/sanjeevini

# pipeline heavy deps (match the Anantham ml-service full image) + app layer
RUN pip install --no-cache-dir \
      rdkit==2024.9.4 dimorphite-dl vina openbabel-wheel \
      fastapi==0.115.6 "uvicorn[standard]==0.34.0" requests==2.32.3 pydantic==2.10.4

COPY app /srv/sanjeevini/app

ENV ANANTHAM_REPO=/opt/anantham \
    ANANTHAM_COMMIT=6619852 \
    WORKSPACE_DIR=/var/lib/sanjeevini \
    PYTHONPYCACHEPREFIX=/var/lib/sanjeevini/tmp/.pycache \
    PYTHONPATH=/opt/anantham/ml-service

EXPOSE 8000
WORKDIR /srv/sanjeevini/app
CMD ["uvicorn", "sanjeevini.api:app", "--host", "0.0.0.0", "--port", "8000"]
