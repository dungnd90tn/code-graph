# Code Graph

Plugin open source giúp AI agent dựng bản đồ source code và lấy context theo đúng symbol, quan hệ và phạm vi cần thiết. Chạy local bằng SQLite/FTS5, cung cấp CLI, MCP server và skill cho agent. Giấy phép MIT.

[Tài liệu đầy đủ bằng tiếng Anh](README.md) · [Kiến trúc](docs/architecture.md) · [Kết nối agent](docs/integrations.md)

## Chạy nhanh

Yêu cầu Python 3.10+, SQLite có FTS5, Linux/macOS hoặc WSL trên Windows. Trong thư mục repo này:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[parsers]'

code-graph --root /duong/dan/project build
code-graph --root /duong/dan/project status
code-graph --root /duong/dan/project search 'PaymentService'
code-graph --root /duong/dan/project context 'payment retry' --max-bytes 12000
code-graph --root /duong/dan/project serve
```

Đặt `--root` trước tên lệnh. Có thể chạy trực tiếp `python3 scripts/code_graph.py` nếu chưa cài package; Python đó vẫn cần parser tương ứng. Chưa giả định repo đã được public trên GitHub hay package đã có trên PyPI.

## Kết nối AI agent

Dùng cấu hình MCP JSON trong [hướng dẫn kết nối](docs/integrations.md), hoặc [ví dụ TOML cho Codex](examples/codex-config.toml). Claude Code có thể tải repo này như plugin bằng `claude --plugin-dir /duong/dan/code-graph`, chạy trong project cần lập bản đồ.

Quy trình agent: `graph_status` → `graph_build` nếu cần → `graph_search` → `graph_context` → `graph_read` để đọc sâu. `graph_map` xem kiến trúc; `graph_path` lần theo đường liên hệ giữa các symbol.

Context ưu tiên kết quả khớp, quan hệ gần, symbol local và source không trùng dòng. Có thể lọc corpus, thư mục, loại declaration và hướng quan hệ. `max_bytes` giới hạn cứng JSON payload; `budget_tokens` chỉ ước lượng bằng số byte UTF-8 chia 4, không phải đếm token chính xác theo từng model.

## Phạm vi hiện tại

Python dùng AST; C#, JS/JSX, TS/TSX dùng tree-sitter. Có tài liệu theo section, SQL declaration và gợi ý EF DbSet. Razor chỉ có component/reference và file inventory cho C# nhúng. Các ngôn ngữ khác được liệt kê rõ trong bảng coverage ở README tiếng Anh; một số chỉ lập bản đồ cấp file.

Các cạnh là bằng chứng cú pháp; không khẳng định runtime dispatch, DI, route HTTP hay message flow. Khi kết quả bị cắt, agent phải thu hẹp query hoặc đọc tiếp. Không tìm thấy bằng truy vấn lexical chưa đủ để kết luận source không có chức năng đó.

Cache đặt trong `.code-graph/` của project đích. Thêm thư mục này vào `.gitignore` của project đó. Build lỗi không thay generation đang dùng; query từ chối cache stale. Phiên bản đầu rebuild toàn bộ và giữ các generation đã publish; chưa có incremental parsing, watcher hay tự động dọn cache.

## Đóng góp

```sh
python -m unittest discover -s tests -v
python scripts/benchmark.py --files 200
```

Xem [CONTRIBUTING.md](CONTRIBUTING.md). Parser mới, cải thiện xếp hạng context và benchmark thực tế là các hướng đóng góp phù hợp.
