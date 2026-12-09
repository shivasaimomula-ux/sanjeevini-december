"""Uvicorn entrypoint: `uvicorn main:app` from the app/ directory."""
from sanjeevini.api import app  # noqa: F401

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("sanjeevini.api:app", host="0.0.0.0", port=8000, reload=False)
