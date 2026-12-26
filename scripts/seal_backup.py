"""Portable authenticated backup transfer drill; separate from rclone crypt."""
import argparse
import base64
import os
from pathlib import Path
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

parser=argparse.ArgumentParser()
parser.add_argument('mode', choices=['encrypt','decrypt'])
parser.add_argument('--key-file', required=True)
parser.add_argument('--input',required=True)
parser.add_argument('--output',required=True)
args=parser.parse_args()
source=Path(args.input).resolve(); target=Path(args.output).resolve()
if target.exists() or source==target: parser.error('Output must be a new file')
key=base64.urlsafe_b64decode(Path(args.key_file).read_bytes().strip())
if len(key)!=32: parser.error('Expected a separate 256-bit backup key')
temporary=target.with_name(target.name+'.partial')
try:
    with source.open('rb') as src, temporary.open('xb') as dst:
        os.chmod(temporary,0o600)
        if args.mode=='encrypt':
            nonce=os.urandom(12); dst.write(b'GLADOBK1'+nonce)
            operation=Cipher(algorithms.AES(key),modes.GCM(nonce)).encryptor()
            remaining=source.stat().st_size
        else:
            if src.read(8)!=b'GLADOBK1': raise ValueError('Unknown encrypted backup format')
            nonce=src.read(12); src.seek(-16,2); tag=src.read(16); src.seek(20)
            operation=Cipher(algorithms.AES(key),modes.GCM(nonce,tag)).decryptor()
            remaining=source.stat().st_size-36
            if remaining<0: raise ValueError('Truncated backup')
        operation.authenticate_additional_data(b'GLADOBK1')
        while remaining:
            chunk=src.read(min(1024*1024,remaining))
            if not chunk: raise ValueError('Unexpected backup EOF')
            remaining-=len(chunk); dst.write(operation.update(chunk))
        dst.write(operation.finalize())
        if args.mode=='encrypt': dst.write(operation.tag)
        dst.flush(); os.fsync(dst.fileno())
    # Hard link atomically refuses overwrite, even if a concurrent process won.
    os.link(temporary,target); temporary.unlink()
except BaseException:
    temporary.unlink(missing_ok=True)
    raise
print('Backup '+args.mode+' completed; authenticated content; no keys logged')
