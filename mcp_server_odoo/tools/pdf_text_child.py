"""Run as a program of its own: a PDF on stdin, its text as JSON on stdout.

A PDF from a stranger can make a parser use all memory or never end. So it is
read in a process with a limit on both, which knows nothing of the server.
"""

import io
import json
import sys

MEMORY = 768 * 1024 * 1024
CPU_SECONDS = 20
MAX_PAGES = 200


def main() -> None:
    limit = int(sys.argv[1])
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
        resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    except (ImportError, ValueError, OSError):
        pass  # not on Windows; the caller's timeout still holds
    try:
        from pypdf import PdfReader
    except ImportError:
        print(json.dumps({"error": "no_reader"}))
        return
    try:
        reader = PdfReader(io.BytesIO(sys.stdin.buffer.read()))
        if reader.is_encrypted and not reader.decrypt(""):
            print(json.dumps({"error": "password"}))
            return
        parts, size = [], 0
        for page in reader.pages[:MAX_PAGES]:
            text = page.extract_text() or ""
            parts.append(text)
            size += len(text)
            if size > limit:
                break
        print(json.dumps({"text": "\n\n".join(parts), "pages": len(reader.pages)}))
    except Exception:
        print(json.dumps({"error": "unreadable"}))


if __name__ == "__main__":
    main()
