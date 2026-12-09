"""Configuration and secret handling owned by the Backend/Runtime.

The package deliberately keeps secret *values* out of every durable record,
agent payload, log line, and Git publication artefact. Agents may inspect
parameter names and metadata; only the Backend writes values after an
authorized user submits them.

Imports stay explicit at submodule level so the package can be used from the
tool layer without introducing import cycles.
"""
