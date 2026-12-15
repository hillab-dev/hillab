"""The audit log plug-in (decision 0016, section 6; decision 0020): the hash-chained JSONL
files, their index, queries, reconciliation and pruning. Core emits events through
``jigworks.audit``; this plug-in installs the sink that keeps them."""
