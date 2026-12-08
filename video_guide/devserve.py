"""Temporary review server. A stop file shuts down only this owned stack."""

import argparse
import os
import time
from video_guide.runtime import CACHE, stack


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--name",default="base-v2")
    parser.add_argument("--initialize",action="store_true")
    args=parser.parse_args()
    directory=CACHE/args.name
    with stack(directory,initialize=args.initialize):
        (directory/"controller.pid").write_text(str(os.getpid()))
        print("VIDEO SANDBOX READY http://127.0.0.1:4184",flush=True)
        while not (directory/"stop").exists():
            time.sleep(.5)
