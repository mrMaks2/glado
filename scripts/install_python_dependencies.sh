#!/bin/sh

set -eu

requirements_file="${1:-requirements.txt}"
primary_index_url="${PIP_INDEX_URL:-https://pypi.org/simple}"
fallback_index_urls="${PIP_FALLBACK_INDEX_URLS:-https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple https://mirrors.aliyun.com/pypi/simple}"

if [ ! -f "$requirements_file" ]; then
    echo "Requirements file not found: $requirements_file" >&2
    exit 1
fi

install_from_index() {
    index_label="$1"
    index_url="$2"
    max_attempts="$3"
    pip_retries="$4"
    pip_timeout="$5"
    attempt=1

    while [ "$attempt" -le "$max_attempts" ]; do
        echo "Installing Python dependencies via ${index_label} (attempt ${attempt}/${max_attempts})"
        if python -m pip install \
            --root-user-action=ignore \
            --index-url "$index_url" \
            --retries "$pip_retries" \
            --timeout "$pip_timeout" \
            --require-hashes \
            -r "$requirements_file"; then
            return 0
        fi

        if [ "$attempt" -lt "$max_attempts" ]; then
            sleep "$((attempt * 10))"
        fi
        attempt="$((attempt + 1))"
    done

    return 1
}

# Do not wait for many minutes when pypi.org itself or its CDN is unreachable.
# Completed downloads remain in pip's cache and are reused by the next index.
if install_from_index "primary PyPI index" "$primary_index_url" 1 2 20; then
    exit 0
fi

echo "Primary PyPI index is unavailable; switching to fallback indexes" >&2

fallback_number=0
for fallback_index_url in $fallback_index_urls; do
    if [ "$fallback_index_url" = "$primary_index_url" ]; then
        continue
    fi

    fallback_number="$((fallback_number + 1))"
    if install_from_index "fallback index ${fallback_number}" "$fallback_index_url" 2 3 30; then
        exit 0
    fi
done

echo "Python dependencies could not be installed from any configured index" >&2
exit 1
