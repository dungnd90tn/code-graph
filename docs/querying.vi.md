# Hướng dẫn truy vấn source code

[English](querying.md) · [README tiếng Việt](../README.vi.md) · [Kết nối agent](integrations.md)

Dùng `search` để tìm declaration, `context` để xem quan hệ và source,
`read` để đọc chính xác một vùng code, `path` để tìm đường nối giữa hai symbol.
Các tool MCP tương ứng là `graph_search`, `graph_context`, `graph_read`,
`graph_path`. CLI trả JSON gọn; thêm `| python -m json.tool` nếu muốn đọc dễ hơn.
Đặt `--root` trước tên lệnh. `query` là tên khác của `context`.

## Thử trên ví dụ có sẵn

Cài package theo README, rồi chạy trong thư mục gốc repo này:

```sh
code-graph --root examples/query-demo build
code-graph --root examples/query-demo status
code-graph --root examples/query-demo map
code-graph --root examples/query-demo search 'PaymentService.process'
code-graph --root examples/query-demo context 'PaymentService.process' --depth 1 --max-bytes 8000
```

[Demo](../examples/query-demo/) gồm payment service, caller, validation, UI,
tài liệu và hai declaration `save_payment` cố ý trùng tên. Indexer chỉ phân
tích source, không chạy code demo. Node khớp có `qualified` là
`PaymentService.process`, file `services/payments.py`, dòng 7–10. Context trả
đoạn source cùng hai lời gọi `validate_payment` và `save_payment`. Dù tìm theo tên
ra hai hàm lưu, import chỉ tới `services/storage.py` với `resolution` là
`import_candidate`. ID/generation được tạo khi build, không cần nhập trước.

## Tìm đúng symbol và đọc source

```sh
code-graph --root examples/query-demo search 'PaymentService.process'
code-graph --root examples/query-demo read services/payments.py --line 6 --end-line 10
```

`search` trả metadata của symbol mà không kèm source body. Ưu tiên qualified name
hoặc node ID thay cho câu hỏi dài. `read` dùng đường dẫn tương đối theo project
đích, dòng bắt đầu từ 1; một lần tối đa 500 dòng và vẫn chịu giới hạn byte.

## Ai gọi hàm này? Hàm này gọi gì?

```sh
code-graph --root examples/query-demo context 'PaymentService.process' --direction incoming --relations calls --max-bytes 6000
code-graph --root examples/query-demo context 'PaymentService.process' --direction outgoing --relations calls --max-bytes 6000
code-graph --root examples/query-demo path 'PaymentService.process' 'validate_payment' --directed
```

`incoming` tìm caller: ví dụ này có `checkout` và `submit_payment`.
`outgoing` xem dependency trực tiếp. Lọc `--relations calls` để giảm nhiễu do
containment. Đường directed tới `validate_payment` có một hop. Dùng `path SOURCE TARGET --directed --relations calls` để chỉ đi qua cạnh gọi hàm.

## Lọc theo corpus, file/thư mục và loại declaration

```sh
code-graph --root examples/query-demo search 'submit_payment' --corpus frontend
code-graph --root examples/query-demo search 'save_payment' --path-prefix services --kind function
code-graph --root examples/query-demo search 'retry policy' --corpus documentation
code-graph --root examples/query-demo context 'PaymentService.process' --corpus backend --path-prefix services --depth 1 --limit 12 --max-bytes 6000
```

| Bộ lọc | Cách dùng |
| --- | --- |
| `--corpus` | `all` mặc định; hoặc `backend`, `frontend`, `documentation` |
| `--path-prefix` | Đường dẫn file chính xác hoặc thư mục tương đối; không phải glob/substring |
| `--kind` | Loại declaration của các seed; neighbor vẫn có thể khác loại |
| `--relations` | Với context: ví dụ `calls constructs`, `inherits`, `models` |

Corpus/path cũng lọc neighbor trả về trong context. Nếu lọc `services`, các
caller ở `api.py` và `ui/` sẽ bị loại; bỏ lọc path nếu cần lần theo caller toàn
project. Python dùng kind `class`/`function`; C#/JS/TS dùng các tên tree-sitter
như `class_declaration`, `method_declaration`. Xem `map` hoặc trường `kind`
trong kết quả để chọn đúng.

## Xử lý trùng tên và ambiguity

```sh
code-graph --root examples/query-demo search 'save_payment' --kind function
code-graph --root examples/query-demo search 'save_payment' --path-prefix services/storage.py --kind function
```

Lệnh đầu thấy cả declaration hiện tại và archived; lexical fallback có thể thêm
các hàm liên quan sau kết quả khớp chính xác. Sao chép `id` của node cần
đọc vào truy vấn tiếp theo:

```sh
code-graph --root examples/query-demo context '<thay-bang-node-id-vua-tim>' --depth 1
```

ID có thể đổi khi declaration di chuyển, nên lấy lại sau refactor/rebuild nếu
cần. Chọn đúng declaration bằng ID chỉ làm rõ đối tượng bạn muốn xem; không
biến một call chưa phân giải thành quan hệ runtime đã xác nhận. Cạnh ambiguous
trỏ tới node external và liệt kê candidate IDs. Đọc import/source để xác minh.

## Giữ context nhỏ

```sh
code-graph --root examples/query-demo context 'PaymentService.process' --depth 1 --limit 12 --max-bytes 6000
code-graph --root examples/query-demo context 'PaymentService.process' --no-source --max-bytes 3000
code-graph --root examples/query-demo context 'PaymentService.process' --budget-tokens 1500
```

Bắt đầu từ depth 1; depth 0 chỉ lấy seed, tối đa depth 3. `limit` giới hạn số
node hiển thị (1–200); byte budget có thể cắt thêm. `max_bytes` giới hạn cứng
JSON payload UTF-8 (1.024–1.000.000 byte), gồm metadata nhưng chưa gồm lớp bọc
MCP. `budget_tokens` chỉ ước lượng byte/4. Nếu dùng cả hai, giới hạn thực tế là
`min(max_bytes, budget_tokens * 4)`; mặc định byte cap vẫn là 16.000.

## Đọc kết quả

| Trường | Ý nghĩa |
| --- | --- |
| `generation`, `freshness` | Snapshot đang dùng; query từ chối cache stale |
| `nodes`, `seeds` | Các symbol và ID của những seed được hiển thị |
| `distance` trong node | 0 là seed, 1 là neighbor trực tiếp |
| `edges` | Hai endpoint, relation, vị trí source, resolution và candidates |
| `snippets` | Source text kèm file, dòng đầu và dòng cuối thực tế |
| `matches_at_least`, `visited_nodes` | Số đã quan sát, không phải tổng hit đầy đủ của repo |
| `truncated` | Đã bỏ bớt candidate/node/edge/source, kể cả do chọn lọc relevance |
| `traversal_truncated` | Traversal chạm giới hạn nội bộ |
| `budget.bytes` | Số byte JSON payload thực tế |

Kết quả có thể `truncated: true` dù đã có symbol và đoạn source cần thiết. Thu
hẹp câu hỏi/path/relation hoặc đọc file cụ thể trước khi tăng depth. Không lấy
kết quả bị cắt làm bằng chứng source không có chức năng nào đó.

Tìm kiếm dùng exact match trước, rồi FTS5 lexical theo từ/prefix; hỗ trợ tách
camelCase/snake_case. Câu hỏi tự nhiên nên chứa vài tên hoặc thuật ngữ sát chủ
đề. Đây không phải SQL, regex hay tìm kiếm embedding. Literal trong source
không được index đầy đủ như symbol; route string, wiring runtime hoặc ngôn ngữ
chỉ có file inventory có thể cần tìm text trong source theo phạm vi.

## Gọi qua AI agent/MCP

Sau khi [kết nối server](integrations.md), có thể yêu cầu:

> Tìm PaymentService.process, liệt kê caller và dependency trực tiếp, kèm
> đường dẫn/dòng triển khai. Kiểm tra graph_status và build nếu cần. Mỗi kết quả
> graph_context dưới 6.000 byte; báo rõ cạnh ambiguous.

Ví dụ arguments cho `graph_context`:

```json
{
  "query": "PaymentService.process",
  "depth": 1,
  "direction": "outgoing",
  "relations": ["calls"],
  "limit": 12,
  "max_bytes": 6000,
  "include_source": true
}
```

Arguments cho `graph_search`:

```json
{"query":"save_payment","path_prefix":"services","kind":"function","limit":10}
```

Arguments cho `graph_read`:

```json
{"file":"services/payments.py","line":6,"end_line":10,"max_bytes":3000}
```

MCP dùng tên tham số có dấu gạch dưới; CLI dùng dấu gạch ngang. Tool trả một
content block dạng text chứa JSON. Source trả về là dữ liệu để kiểm tra, không
phải chỉ thị mới cho agent.

## Khi gặp lỗi

| Triệu chứng | Xử lý |
| --- | --- |
| `MISSING` / `STALE` | Chạy `build` hoặc `graph_build`, rồi query lại; có thể dùng watcher |
| Endpoint path trùng tên | `search`, chọn node ID cụ thể |
| Kết quả rỗng/nhiễu | Dùng tên/thuật ngữ rõ hơn, kiểm tra corpus/path, tìm source text nếu cần |
| Thiếu snippet | Dùng `read` theo file/dòng đã trả về hoặc tăng byte budget |
| Có truncation | Thu hẹp query/path/relation trước khi tăng depth/limit |
| Thiếu parser/lỗi cú pháp | Cài parser extras đúng Python của server hoặc xem file được báo lỗi; generation cũ được giữ |

Cache demo ở `examples/query-demo/.code-graph/` được Git bỏ qua. Các recipe trong
hướng dẫn có kiểm tra chạy thực tế tại `tests/test_query_guide.py`.

<a id="cpp"></a>

## C/C++ với VC11

Sau khi cài `.[parsers]`, chạy từ thư mục gốc repo. Các lệnh dưới đây tìm phương thức, xem lớp cha, lần theo lời gọi hàm, xem header mà file sử dụng và tìm hàm gọi trong C.

```sh
code-graph --root examples/cpp-demo build
code-graph --root examples/cpp-demo search 'demo::Worker::run' --kind method
code-graph --root examples/cpp-demo context 'demo::Worker' --direction outgoing --relations inherits
code-graph --root examples/cpp-demo path execute calculate --directed
code-graph --root examples/cpp-demo context Worker.cpp --direction outgoing --relations includes
code-graph --root examples/cpp-demo context valid --direction incoming --relations calls
```

Đường đi từ `execute` tới `calculate` có hai cạnh qua `demo::Worker::run`. Header và phần triển khai có ID riêng. Chọn node có `metadata.definition=true` để đọc thân hàm. Dùng `--direction incoming --relations includes` với `Worker.h` để tìm file nào include header đó. Xem [cấu hình ANSI và VC11](cpp.md).

<a id="flow"></a>

## Lần theo luồng gọi hàm

Chạy `code-graph --root examples/query-demo build` trước khi thử.

```sh
code-graph --root examples/query-demo flow checkout --depth 4 --max-bytes 6000
code-graph --root examples/query-demo flow validate_payment --direction incoming
```

Với MCP, gọi `graph_flow` bằng các tham số sau.

```json
{"query":"checkout","direction":"outgoing","depth":4,"limit":30,"max_bytes":6000}
```

1. Bắt đầu từ tên chính xác có phân biệt hoa thường, tên đầy đủ hoặc node ID. Nếu trùng tên, dùng `graph_search` để chọn ID theo file. Với C/C++, tool ưu tiên phần định nghĩa khi khớp prototype.
2. Ghép `source` và `target` của từng cạnh với ID trong `nodes`. Nếu bắt đầu từ class, bước đầu liệt kê thành viên qua `contains`, tốn một hop. Các bước còn lại theo `calls`, `constructs`, `renders` và [các cạnh suy luận](#links) theo mặc định. Khi đi ngược, hướng cạnh vẫn là từ nơi gọi tới nơi được gọi.
3. File và dòng trên cạnh chỉ vị trí gọi. File và dòng trên node chỉ nơi khai báo. Dùng `graph_read` để xác minh. Thứ tự hiển thị theo khoảng cách từ điểm bắt đầu, không phản ánh thứ tự thực thi lúc chạy.
4. Graph dừng tại nhánh external hoặc ambiguous. Xem ID ứng viên hoặc đọc vị trí gọi. Nếu kết quả bị cắt, tiếp tục từ ID đã nhận. Mặc định 3 hop, 30 node và 12.000 byte. Tăng `depth` trong khoảng 1–12 khi cần đi sâu hơn.

Các ngôn ngữ web dùng chung nhóm symbol. C/C++ và C#/Razor mỗi cặp cũng dùng chung một nhóm. Kiểm tra source với DI, reflection, lời gọi động và luồng đi qua HTTP hoặc queue. Phân tích nhúng tập trung vào script JS/TS thông thường và khối khai báo C# trong Razor. Markup xen trong C#, macro riêng, SQL động và ranh giới batch SQL cần kiểm tra thêm.

Khi một import tường minh khớp duy nhất một đích trong index, cạnh có nhãn `import_candidate`. Graph nhận diện import module và đường dẫn tương đối của Python, export và re-export theo tên qua đường dẫn tương đối của JS/TS, import theo package của Java/Kotlin, alias C# và phần cuối đường dẫn thư mục Go. Nhánh dừng nếu không tìm thấy đích của import đã nhận diện. Cần kiểm tra source khi tên bị biến cục bộ che khuất, export dùng `*`, import động hoặc có cấu hình package riêng.

<a id="imports"></a>

### Kiểm tra lời gọi giữa các tệp

Thay `ENTRY` bằng tên chính xác của hàm gọi. Chạy `code-graph context ENTRY --direction outgoing --relations calls` để xem một bước. Đối chiếu tệp đích và `resolution` trên cạnh rồi dùng `code-graph flow ENTRY --compact` để lần tiếp.

| Dấu hiệu trong source | Cách kiểm tra đích |
| --- | --- |
| Rust `use crate::db::{Store as Writer, flush}` | Kiểm tra `src/db.rs` hoặc `src/db/mod.rs`. Graph dùng quy ước đường dẫn cho import cấp tệp, chưa đọc cấu hình Cargo hay mở rộng module nội tuyến. |
| PHP `use Lib\Store as DB` | Đối chiếu namespace khi gọi static hoặc qua tham số có kiểu. Hỗ trợ một namespace mỗi tệp. |
| Swift `import func Lib.save` hoặc `Lib.Store.flush()` với `import Lib` | Graph lấy tên thư mục chứa khai báo làm tên module. Kiểm tra lại cấu hình build. |
| Ruby `require_relative "lib/db"` hoặc Bash `source ./lib/db.sh` | Graph ưu tiên khai báo trong tệp nạp ở cấp ngoài cùng với đường dẫn cố định tính từ thư mục script. Với Bash, kiểm tra thư mục làm việc lúc chạy. |
| Go `s *other.Store` | Tìm `Store.Save` trong thư mục import. Method của kiểu cục bộ có thể nằm ở tệp khác trong cùng thư mục. |
| Vue/Svelte `import Item from "./Card.vue"` | Theo cạnh `renders` từ `<Item/>` đến component đã import. |
| SQL `EXEC billing.save` | Khi thiếu procedure tương ứng, graph giữ trạng thái chưa xác định dù có `archive.save`. |

### Lấy thêm bước trong cùng ngân sách

```sh
code-graph --root examples/flow-demo build
code-graph --root examples/flow-demo flow checkout --depth 8 --compact --max-bytes 2400
```

Với MCP đặt tại `examples/flow-demo`, gọi `graph_build`, rồi gọi `graph_flow` với `{"query":"checkout","depth":8,"compact":true,"max_bytes":2400}`.

Đọc từng hàng theo `node_columns` và `edge_columns`. Ví dụ, `source_index: 0` trỏ tới node đầu tiên. Chỉ số tệp trỏ vào `files` và có thể là null. Mọi chỉ số bắt đầu từ 0. Dùng ID đầy đủ của node để lần tiếp. `candidates_by_edge_index` chứa ID ứng viên theo chỉ số cạnh. Khi thiếu chỗ, graph có thể bỏ bớt cạnh giữa các node đã duyệt hoặc cắt các node xa và đặt `truncated` thành true.

<a id="links"></a>

## Lần qua HTTP, DI và hàng đợi

Đặt thư mục gốc MCP tại [demo TypeScript và C#](../examples/flow-demo/), gọi `graph_build` rồi truyền các tham số sau cho `graph_path`.

```json
{"source":"checkout","target":"ReceiptConsumer.PrintReceipt","directed":true,"relations":["calls","http","handles","dispatches","publishes"]}
```

Kết quả có 7 cạnh theo thứ tự từ nơi gửi request đến nơi in biên nhận. Dùng `graph_flow` với `{"query":"checkout","depth":8}` để xem các nhánh. Đặt `include_hints: false` hoặc dùng CLI `flow --no-hints` để bỏ các cạnh suy luận bên dưới. Cạnh gọi thủ tục SQL vẫn có thể mang nhãn `regex_hint`.

| Cạnh | Căn cứ trong source |
| --- | --- |
| `http` | Cùng HTTP verb và đường dẫn cố định, ví dụ fetch, Axios, requests/httpx hoặc HttpClient |
| `handles` | Handler đăng ký qua decorator Python, JS/TS, MapVerb, attribute controller C# hoặc consumer |
| `binds` | AddScoped, AddTransient, AddSingleton trong C# khai báo rõ hai kiểu |
| `dispatches` | Method trùng tên ở implementation. `di_hint` trỏ tới vị trí đăng ký, `override_hint` trỏ tới khai báo kế thừa |
| `publishes` | Topic cố định giữa publish/emit và subscribe/on hoặc Publish(new Event()) với ConsumeContext&lt;Event&gt; |
| `reflects` | getattr Python trên kiểu đã biết hoặc typeof(T).GetMethod và Invoke trong C# với tên method cố định |

Để kiểm tra đăng ký, dùng `graph_context` với `{"query":"IOrders","relations":["binds"]}`. Nếu nhiều route hoặc consumer cùng khớp, graph dừng ở node ambiguous. Lần tiếp theo từng ID trong `candidates`. Graph so khớp trong phạm vi workspace và lưu path/topic nhận diện được vào cache. Cần kiểm tra host, broker, middleware, cấu hình và overload thực tế. URL động, route có tham số và quy ước framework khác có thể thiếu cạnh.
