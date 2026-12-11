import argparse

import uvicorn

from backend.media import MAX_MESSAGE


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the local voice agent.")
    parser.add_argument("--container", action="store_true", help="Bind inside Docker. Map the published port to host loopback.")
    args = parser.parse_args()
    uvicorn.run(
        "backend.app:app",
        host="0.0.0.0" if args.container else "127.0.0.1",
        port=8000,
        proxy_headers=False,
        ws="websockets-sansio",
        ws_max_size=MAX_MESSAGE,
        ws_per_message_deflate=False,
    )
