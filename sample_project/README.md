# Gemini Hands sample project

A tiny fake project used to smoke-test the read-only `gemini_hands` MCP server.

## Structure

```
sample_project/
├── README.md
├── .env          (dummy secret — must be blocked by the server)
└── src/
    ├── main.py   (contains GEMINI_HANDS_SMOKE_MARKER_20261208)
    └── util.py
```

## Purpose

The server only exposes two read-only tools (`list_tree`, `read_file`) and
enforces: allow-listed roots, sensitive-file blocking, output caps, and an
audit log. This tree is the default allowed root when
`GEMINI_HANDS_ALLOWED_ROOTS` is not set.
