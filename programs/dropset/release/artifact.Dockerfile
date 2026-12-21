# The published mainnet artifact: the program and its two records, and nothing
# else. Built by `make program-artifact-image` from target/deploy/ after
# `make program-mainnet` has checked the artifact's sha256 against the release
# file; tagged with the release's version.
FROM scratch
COPY dropset_mainnet.so dropset_mainnet.so.sha256 \
    dropset_mainnet.so.provenance.json /
