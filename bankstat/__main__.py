"""Run the local HTTP server with `python -m bankstat`."""

import uvicorn


if __name__ == "__main__":
    uvicorn.run("bankstat.api:app", host="127.0.0.1", port=8000)
