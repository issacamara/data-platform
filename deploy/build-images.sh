#!/usr/bin/env bash
# Build each role's image once. Usage: build-images.sh --push|--load ROLE...
# The tag is the Dockerfile's SHA-256, which the playbooks compute the same way.
set -euo pipefail

output=${1:?specify --push or --load}
shift
: "${IMAGE_REGISTRY:?}"
if [[ $output == --push ]]; then
  docker login --username oauth2accesstoken --password-stdin "https://${IMAGE_REGISTRY%%/*}" <<<"${IMAGE_REGISTRY_TOKEN:?}"
fi

for role in "$@"; do
  image=$IMAGE_REGISTRY/$role:$(openssl dgst -sha256 -r "images/$role/Dockerfile" | cut -d' ' -f1)
  if [[ $output == --push ]] && docker manifest inspect "$image" >/dev/null 2>&1; then
    echo "Already built: $image"
    continue
  fi
  timeout --kill-after=10s 12m docker buildx build "$output" --tag "$image" - < "images/$role/Dockerfile"
done
