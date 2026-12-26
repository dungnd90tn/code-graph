# C/C++, VC11 and ANSI source files

Install the grammar extra from the checkout with `python -m pip install -e '.[parsers]'`.
Try the [English queries](querying.md#cpp) or [ví dụ truy vấn tiếng Việt](querying.vi.md#cpp)
against [the demo](../examples/cpp-demo/). No Visual Studio installation is required.

For an existing project, merge these optional settings into the root `code-graph.json`.

```json
{
  "cpp_encoding": "auto",
  "cpp_header_language": "cpp",
  "cpp_include_dirs": ["src", "include", "shared/sdk/include"]
}
```

Use directories already selected by the repository scope. An include directory
does not override exclusions. The default excludes `vendor`, so replace the last
example path with a directory in your scope or adjust `exclude_dirs` as needed.

| Setting | Behavior |
| --- | --- |
| `cpp_encoding` | `auto` tries strict UTF-8 and then Windows-1252. A UTF-8 BOM always wins. An explicit code page such as `cp1258`, `cp932` or `cp1252` applies to every C/C++ file without a BOM. |
| `cpp_header_language` | Use `cpp` for lowercase `.h` by default, or `c` for C headers. Lowercase `.c` uses C. C++ covers `.C`, `.cc`, `.cpp`, `.cxx`, `.H`, `.hh`, `.hpp`, `.hxx`, `.ipp`, `.inl` and `.tpp`. |
| `cpp_include_dirs` | Ordered repository-relative directories, empty by default. Quoted includes first search their own directory. Both quoted and angle includes then use these roots, followed by indexed path-suffix matching. |

**ANSI phụ thuộc code page của project.** Với source tiếng Việt lưu theo Windows-1258,
đặt `"cpp_encoding": "cp1258"` rồi chạy lại `build`. Chế độ `auto` thử UTF-8 trước,
sau đó dùng Windows-1252 nên có thể hiển thị sai dấu với code page khác. Nếu project
trộn nhiều bảng mã, hãy chuẩn hóa sang UTF-8 có BOM hoặc lập graph riêng theo thư mục.
Kiểm tra `metadata.encoding` của node file và dùng `read` để đối chiếu văn bản gốc.

The same decoder handles extraction, context and source reads. Fingerprints use the
original bytes. A decoding error stops publication. Changing the encoding or header
grammar invalidates extraction fragments. Include roots can change without reparsing
unchanged files because the builder resolves includes again across the full snapshot.

## Interpreting a graph

- Query `class`, `struct`, `function` or `method` using `--kind`. Qualified names use
  `::`. A method defined outside its class links to the indexed class when unique.
  Header prototypes and implementations retain separate source locations.
- `calls` uses names, enclosing scopes and simple local receiver declarations.
  Matching implementations take precedence over prototypes. Competing overloads
  can remain ambiguous. `inherits` records direct bases including multiple inheritance.
- `includes` connects file nodes. Path matching tolerates Windows separators and
  case differences. Multiple candidates remain ambiguous. Missing SDK headers
  and macro includes remain external. The indexer never opens a path supplied by
  an include directive. It uses only files in the graph.
- VC11 compatibility covers common MSVC forms such as `__declspec(dllexport)`,
  `__cdecl`, `__stdcall`, `WINAPI`, `CALLBACK`, class export macros ending in
  `_API`, `afx_msg` and selected standalone MFC message-map macros. The parser
  masks recognized annotations when needed while preserving line positions.
  File nodes record `metadata.vc_compatibility` when masking was applied.
  Source reads return the original text.

The graph describes syntax. It does not run the preprocessor, read Visual Studio
build settings, select active conditional branches, resolve virtual dispatch or
infer function pointer targets. Project-specific macros and unsupported MSVC
extensions can cause a parse error. Check the reported file and lines. Failed
builds preserve the previous generation.

For MCP, call `graph_context` with the file name as a seed to inspect include dependencies.

```json
{"query":"Worker.cpp","kind":"file","direction":"outgoing","relations":["includes"],"max_bytes":4000}
```
