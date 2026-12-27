# Code Graph

![Code Graph — bản đồ source và context có trích dẫn cho AI agent](docs/assets/code-graph-hero.svg)

Plugin open source giúp AI agent dựng bản đồ source code và lấy context theo đúng symbol, quan hệ và phạm vi cần thiết. Chạy local bằng SQLite/FTS5, cung cấp CLI, MCP server và skill cho agent. Giấy phép MIT.

[Tài liệu đầy đủ bằng tiếng Anh](README.md) · [Hướng dẫn truy vấn](docs/querying.vi.md) · [Kiến trúc](docs/architecture.md) · [Kết nối agent](docs/integrations.md)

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

Đặt `--root` trước tên lệnh. Có thể chạy trực tiếp `python3 scripts/code_graph.py` nếu chưa cài package; Python đó vẫn cần parser tương ứng. Hướng dẫn cài đặt dùng bản checkout, không cần package đã được phát hành trên PyPI.

## Truy vấn như thế nào?

Sau khi cài package, chạy demo này ngay trong thư mục gốc repo:

```sh
code-graph --root examples/query-demo build
code-graph --root examples/query-demo search 'PaymentService.process'
code-graph --root examples/query-demo context 'PaymentService.process' --depth 1 --max-bytes 6000
code-graph --root examples/query-demo context 'PaymentService.process' --direction incoming --relations calls
code-graph --root examples/query-demo context 'PaymentService.process' --direction outgoing --relations calls
code-graph --root examples/query-demo path 'PaymentService.process' 'validate_payment' --directed
code-graph --root examples/query-demo read services/payments.py --line 6 --end-line 10
code-graph --root examples/query-demo search 'retry policy' --corpus documentation
```

`incoming` tìm caller (`checkout`, `submit_payment` trong demo). Dùng `outgoing` để xem lời gọi kiểm tra dữ liệu và ghi vào `services/storage.py`. Thay `examples/query-demo` bằng project đích và dùng symbol của project đó. Thêm `| python -m json.tool` nếu muốn format JSON.

Xem **[hướng dẫn truy vấn chi tiết](docs/querying.vi.md)** để lọc corpus/path/kind, xử lý trùng tên bằng node ID, chọn ngân sách context, hiểu response và gọi tool qua MCP/AI agent.

[Truy vấn C/C++ trên demo VC11](docs/querying.vi.md#cpp)

## Lần theo luồng gọi hàm

```sh
code-graph --root examples/query-demo flow checkout --depth 4
code-graph --root examples/query-demo flow validate_payment --direction incoming
code-graph --root examples/query-demo flow PaymentService --max-bytes 6000
```

Từ `checkout`, agent có thể lần tới `PaymentService.process` rồi `validate_payment`. Tìm `save_payment` trả về cả hai khai báo. Khi lần luồng, graph theo import tới `services/storage.py`. Thêm `--compact` vào `flow` hoặc truyền `"compact": true` cho MCP `graph_flow` để tránh lặp đường dẫn tệp. Xem [hướng dẫn flow và MCP](docs/querying.vi.md#flow).

### Theo luồng từ giao diện tới consumer

Trong [demo TypeScript và C#](examples/flow-demo/), một request đi qua endpoint, interface, implementation và consumer. Dùng `path` để chỉ lấy đường nối hai đầu với từng vị trí gọi. Cài `.[parsers]` trước khi chạy.

```sh
code-graph --root examples/flow-demo build
code-graph --root examples/flow-demo flow checkout --depth 8
code-graph --root examples/flow-demo flow ReceiptConsumer.PrintReceipt --direction incoming --depth 8
code-graph --root examples/flow-demo path checkout ReceiptConsumer.PrintReceipt --directed --relations calls http handles dispatches publishes
```

```mermaid
flowchart LR
    A[checkout] -->|http| B[POST /orders]
    B -->|handles| C[Endpoint.Submit]
    C -->|calls| D[IOrders.Save]
    D -->|dispatches| E[Orders.Save]
    E -->|publishes| F[OrderSaved]
    F -->|handles| G[ReceiptConsumer.Consume]
    G -->|calls| H[PrintReceipt]
```

Đây là ví dụ phân tích tĩnh. Xem `resolution` và vị trí đăng ký trước khi kết luận về runtime. [Cách đọc các cạnh suy luận](docs/querying.vi.md#links).

## Kết nối AI agent

Dùng cấu hình MCP JSON trong [hướng dẫn kết nối](docs/integrations.md), hoặc [ví dụ TOML cho Codex](examples/codex-config.toml). Claude Code có thể tải repo này như plugin bằng `claude --plugin-dir /duong/dan/code-graph`, chạy trong project cần lập bản đồ.

![Minh họa truy vấn symbol, trích dẫn source và quan hệ chưa phân giải rõ](docs/assets/evidence-workflow.svg)

Quy trình agent: `graph_status` → `graph_build` nếu cần → `graph_search` → `graph_context` → `graph_read` để đọc sâu. `graph_map` xem kiến trúc; `graph_path` lần theo đường liên hệ giữa các symbol.

Context ưu tiên kết quả khớp, quan hệ gần, symbol local và source không trùng dòng. Có thể lọc corpus, thư mục, loại declaration và hướng quan hệ. `max_bytes` giới hạn cứng JSON payload; `budget_tokens` chỉ ước lượng bằng số byte UTF-8 chia 4, không phải đếm token chính xác theo từng model.

## Phạm vi hiện tại

Python dùng AST. C, C++, C#, JS/JSX và TS/TSX dùng Tree-sitter. Với C/C++, bạn có thể tìm class, struct, hàm, phương thức, quan hệ kế thừa, lời gọi hàm và `#include`. Xem [cấu hình VC11 và ANSI](docs/cpp.md). Có tài liệu theo section, SQL declaration và gợi ý EF DbSet. Graph cũng phân tích Go, Rust, Java, Kotlin, Swift, PHP, Ruby, Bash, script JS/TS trong Vue/Svelte và C# trong khối `@code` hoặc `@functions` của Razor. SQL hỗ trợ dấu hiệu gọi thủ tục và tham chiếu bảng. JSON, TOML, XML, csproj vẫn ở mức danh mục file. Cài lại `python -m pip install -e '.[parsers]'` và chạy `build` để cập nhật graph cũ.

Các cạnh là bằng chứng cú pháp; không khẳng định runtime dispatch, DI, route HTTP hay message flow. Khi kết quả bị cắt, agent phải thu hẹp query hoặc đọc tiếp. Không tìm thấy bằng truy vấn lexical chưa đủ để kết luận source không có chức năng đó.

## Incremental build, watcher và retention

![Kiến trúc: parse file thay đổi, tái dùng file không đổi, resolve toàn cục và xuất context theo ngân sách](docs/assets/architecture.svg)

Graph có thể phân biệt các hàm trùng tên qua `use` của Rust, namespace PHP, module Swift, kiểu con trỏ Go và alias component Vue/Svelte. Với Ruby và Bash, graph ưu tiên tệp nạp bằng đường dẫn tương đối cố định. Xem [phạm vi và giới hạn từng ngôn ngữ](docs/querying.vi.md#imports).

Build chỉ parse lại file thêm/sửa, tái dùng fragment của file không đổi và phân giải lại toàn bộ quan hệ. Khi thêm/xóa declaration, các cạnh của file không đổi vẫn cập nhật đúng. Build không có thay đổi giữ nguyên generation. Kết quả có `parsed_files`, `reused_files`, `removed_files`; `build --full` buộc parse toàn bộ. Snapshot SQLite vẫn được xuất bản đầy đủ sau mỗi thay đổi.

```sh
code-graph --root /duong/dan/project build
code-graph --root /duong/dan/project build --full
code-graph --root /duong/dan/project watch --interval 1 --debounce 0.5
code-graph --root /duong/dan/project cache status
code-graph --root /duong/dan/project cache pin current --reason "Giữ bằng chứng review"
code-graph --root /duong/dan/project cache prune --keep 2
code-graph --root /duong/dan/project cache prune --keep 2 --apply
```

Watcher chạy foreground, gộp các chỉnh sửa liên tiếp bằng debounce và phát JSON event. Build lỗi giữ nguyên snapshot cũ; watcher phục hồi khi source được sửa, tự thử lại khi gặp lỗi scan/lock tạm thời. Dừng bằng Ctrl+C, hoặc dùng `watch --once` để kiểm tra/build một lần.

Cache nằm trong `.code-graph/` của project đích; thêm thư mục này vào `.gitignore`. Mặc định tự dọn sau build thành công, giữ current và một bản backup do cùng cache manager tạo. Pin, reader lease, tuổi tối thiểu, file lạ và generation legacy/foreign đều được bảo vệ. `cache prune` chỉ xem trước; `--apply` mới xóa các bản đủ điều kiện. Có thể tắt tự dọn bằng `cache config --auto-prune off`. Reader SQLite ngoài plugin cần tự phối hợp vì không giữ lease của plugin.

## Benchmark có thể chạy lại

![Benchmark thực đo trên 1.000 file Python tổng hợp: full, no-change, incremental và forced full build](docs/assets/benchmark.svg)

[Dữ liệu đo](docs/assets/benchmark.json) và script tái tạo biểu đồ được lưu cùng repo. Đây là fixture tổng hợp, thời gian phụ thuộc máy; không phải đánh giá độ chính xác của LLM hay khẳng định mức tiết kiệm token cho mọi project.

```sh
python scripts/benchmark.py --files 1000 --output /tmp/benchmark.json
python scripts/render_benchmark.py /tmp/benchmark.json /tmp/benchmark.svg
```

## Đóng góp

```sh
python -m unittest discover -s tests -v
python scripts/benchmark.py --files 200
```

Xem [CONTRIBUTING.md](CONTRIBUTING.md). Parser mới, cải thiện xếp hạng context và benchmark thực tế là các hướng đóng góp phù hợp.
