"""commec 2.1.0 database revisions, and the checksums of what they unpack to.

``ARCHIVES`` are the sidecar ``.sha256`` files ``commec setup`` verifies, fetched from
databases.commec.io (the host publishes them beside each archive) when the revisions were
pinned. ``FILES`` are SHA-256 digests of what the four archives unpack to, computed by
``jackpot refdata``'s own directory digest after a download verified against ``ARCHIVES``:
a ``/`` key digests the whole component, the others are the index files the search tools open.
"""

# ruff: noqa: E501

# component -> revision, and the SHA-256 of its .tar.zst (published beside the archive)
REVISIONS = {
    "biorisk": "1.3",
    "best_match": "1.0",
    "low_concern": "1.1",
    "control_lists": "1.1",
}
SHA256 = {
    "biorisk": "aaaea5a36d8f81afd3a080100da54fd355ca3009bf693311b895763e53020469",  # pragma: allowlist secret
    "best_match": "285986aca6e2ae2cd6a0bf6ea0c09eeb68f703a1dc35cba016c1b46c779cff70",  # pragma: allowlist secret
    "low_concern": "2fa92fb29ceb3333e2344195811b9e9a16f1112963cf003cc2a2600d8994011d",  # pragma: allowlist secret
    "control_lists": "b6d04e67cb9ddb57560fff2005071c30579c24b787cda495a8214929e92e6707",  # pragma: allowlist secret
}
ARCHIVES = {name: (REVISIONS[name], SHA256[name]) for name in REVISIONS}

FILES = {
    "biorisk/": "sha256:9a4e3dbfabfef0473b344667480c056f57d05bdcb5f0b94c2d727fc095d4eed4",
    "control_lists/": "sha256:bdec3ebe5e7f527e2c8c6202d7871d13dd4414689fd4b77557e369219ddbd9d9",
    "low_concern/": "sha256:e9bd0cf6ec6a16e2960200069398adf71126305f804ce83bdcf8e2f75c9b9043",
    "best_match/": "sha256:0716a650252d06434e6fa08d5059b713802de696b5d290fef1235f7022d0c759",
    "biorisk/manifest.json": "sha256:5672e63157d98294fadfe02713550d60c03908ac8e609c763ea9478ea8406d60",
    "biorisk/biorisk.hmm.h3i": "sha256:c305d5c9c9b4dd49b93d165ecdc7e3c6145ece762ff1a1e46ffb95f66537a300",
    "best_match/manifest.json": "sha256:845052e088c9df02663bfd37068860e07e860da29172913aa28b04e6780c3e08",
    "best_match/protein/prot.pal": "sha256:1569247bee03a6367a75e975a1b51614666ad9bf40c8ec719bd6a4843c796493",
    "best_match/protein/prot.pjs": "sha256:badf819919153a3246e2ebc9f5392c876ef3e90baa6584b6817a44ef9f442fee",
    "best_match/nucleotide/nucl.nal": "sha256:46f4cc990e23668b226df4a984a12b11deb7db8766e029096f4982673632f482",
    "best_match/nucleotide/nucl.njs": "sha256:0923e5ef7414ae2ab6b7054a3459948feccd5d48ff8a6528343ce0e82ac52848",
    "low_concern/manifest.json": "sha256:260a4255809e54b599a9daef83e970b43a4f283a09ee2edb86cc0ae00767a65f",
    "low_concern/protein/low_concern.hmm.h3i": "sha256:9e63553c24063a4bb516389cb03df2abaaa9774e617079a0ecf5aa0abb6ded58",
    "low_concern/dna/low_concern.fasta.nin": "sha256:4da912ec4925ec2f3ca3e8f8c8bd61a3050d72424e929656c80aae37eca285e0",
    "low_concern/rna/low_concern.cm.i1i": "sha256:18dba519d680c2d4d7229e5aa12d0463b0bbf5173b906b47453ff071ec98471e",
    "control_lists/manifest.json": "sha256:e464315d55c2976cd257a80d1082d448a65a89d83b457ccbad7796e20ebf9759",
    "control_lists/region_definitions.json": "sha256:a7cb21c6a5091704133ea3dba95ca5c6d126e335a993df5f2e258b27f76b2476",
}
