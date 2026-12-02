import os
import uvicorn
from .app import create_app

def main() -> None:
    port = int(os.environ.get("STONIC_PORT", "8765"))
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning", ws_max_size=2_000_000)

if __name__ == "__main__":
    main()
