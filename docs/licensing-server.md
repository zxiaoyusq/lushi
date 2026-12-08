# 商业授权服务端

本目录对应 `license_server` Python 包，负责签发和续期授权。客户安装包只需附公开授权配置和客户端验证代码。服务端包、私钥及数据库由发行者保管。

0.3.2 支持签发设备绑定的离线授权文件。继续使用激活码时，同机联调可用 `127.0.0.1`，异机联网激活需配置收件人可访问的 HTTPS 服务。全期凭证可离线使用至签名到期日。

## 安装和初始化

服务端支持 Python 3.10+。在单独的服务端目录或虚拟环境中运行：

```powershell
python -m pip install -r requirements-license-server.txt
python -m license_server --data-dir "$env:LOCALAPPDATA\LushiLicenseServer" init
```

`--data-dir` 必须显式指定。初始化生成：

| 文件 | 用途 | 能否交给客户 |
| --- | --- | --- |
| `private_key.pem` | Ed25519 私钥，PKCS#8 PEM | 不能 |
| `licenses.sqlite3` 及 WAL/SHM 文件 | 授权、设备席位、审计记录 | 不能 |
| `public-key.json` | Ed25519 公钥，32 字节的无填充 base64url | 可以，只交付其公钥字段 |

`init` 不覆盖已有文件。Linux 下目录默认 `0700`、私钥 `0600`；Windows 下应把服务端数据目录 ACL 限制为运行服务的账户及必要的管理员。私钥是服务端可读取的未加密 PEM，应放在受保护的磁盘及备份中。

不要把真实私钥放进源码仓库、客户 ZIP、安装包、支持工单或聊天记录。公钥必须随正式客户端可信发行，不能从未验证的激活响应中自动替换。

## 管理员 CLI

管理功能只有本机 CLI，没有公开的管理员 HTTP 接口。

### 异机离线授权

在收件人的客户端中打开「授权激活」，复制设备编号。发行者用现有签名身份为该编号签发授权。

```powershell
.\tools\license_admin.ps1 issue-offline -DeviceId '<设备编号>' -Days 30
```

命令在发行者私有目录的 `issued/` 中保存 `.lushi-license`，终端仅显示授权摘要和 `license_file` 路径。把该文件单独交给收件人。在 0.3.2 或更新版本的「授权激活」页点「导入离线授权」。客户端会核对签名、设备编号和有效期，校验通过后保存到 `runtime/license.json`。

签发会在授权数据库中创建一条单设备授权及席位记录。`-ExpiresAt` 可指定带时区的到期时刻。离线凭证在设备上有效至签名到期，数据库撤销将在下一次联网验证时生效。

### 激活码及授权管理

```powershell
# 签发 30 天、最多 1 台设备的授权
python -m license_server --data-dir "$env:LOCALAPPDATA\LushiLicenseServer" issue --days 30 --max-devices 1 --plan standard

# 或使用明确时区的到期时刻
python -m license_server --data-dir "$env:LOCALAPPDATA\LushiLicenseServer" issue --expires-at "2026-12-31T23:59:59+08:00" --max-devices 2

# 查看授权和已绑定设备；不返回激活码或激活码哈希
python -m license_server --data-dir "$env:LOCALAPPDATA\LushiLicenseServer" list
python -m license_server --data-dir "$env:LOCALAPPDATA\LushiLicenseServer" list --license-id "<license_id>"

# 撤销授权，后续激活和刷新将被拒绝
python -m license_server --data-dir "$env:LOCALAPPDATA\LushiLicenseServer" revoke "<license_id>"

# 释放指定设备或全部设备名额
python -m license_server --data-dir "$env:LOCALAPPDATA\LushiLicenseServer" reset-device "<license_id>" --device-id "<64位小写SHA256>"
python -m license_server --data-dir "$env:LOCALAPPDATA\LushiLicenseServer" reset-device "<license_id>" --all
```

激活码格式为 `LS1-` 加 32 字节密码学随机数据的 base64url 编码，包含 256 位随机熵。明文只在 `issue` 的结果中显示一次，由管理员安全交付客户；数据库只保存 SHA-256 哈希，无法通过 `list` 找回原码。密钥丢失时应撤销旧授权并签发新授权。

同一激活码在同一设备上重复激活只使用一个名额。名额不会随短期租约过期自动释放；更换设备使用 `reset-device`。重置后重新激活会获得新的 `device_slot_id`，旧租约即使签名仍有效，也不能续期。

### 本机发行者便利脚本

项目中的 `tools/license_admin.ps1` 仅供发行者使用，不能放进客户安装包。默认私有目录是项目旁边的 `lushi-licensing-private`（例如项目在 `E:\dev\lushi` 时，私有目录为 `E:\dev\lushi-licensing-private`）。脚本拒绝将私有目录放在项目里面。

```powershell
# 仅首次初始化；已有私有数据时不要重复 init
.\tools\license_admin.ps1 init

# 不把明文激活码打印到终端或普通日志；保存到私有 issued 子目录
.\tools\license_admin.ps1 issue -Days 30 -MaxDevices 1 -Plan standard

# 指定私有目录内的交付文件；已有同名文件会被拒绝，不会覆盖
.\tools\license_admin.ps1 issue -Days 90 -OutputFile 'issued\customer-001.json'

.\tools\license_admin.ps1 list
.\tools\license_admin.ps1 revoke -LicenseId '<license_id>'
.\tools\license_admin.ps1 reset-device -LicenseId '<license_id>' -AllDevices
.\tools\license_admin.ps1 serve -LeaseSeconds 3600 -RefreshSeconds 600
```

`issue` 只显示授权 ID、到期秒数、名额和 `owner_file` 路径。管理员在本机打开该私有文件取得激活码，单独安全交付指定客户；不要发送整个 owner 文件夹或开启会记录文件内容的终端转录。输出文件只允许位于私有目录中。默认使用项目 `.venv` 的 Python，也可指定 `-Python` 和 `-DataDir`。如果签发后磁盘写入失败，应先用 `list` 核对并撤销未交付的授权，再重新签发。

## 启动 API

本地联调：

```powershell
python -m license_server --data-dir "$env:LOCALAPPDATA\LushiLicenseServer" serve --host 127.0.0.1 --port 8766
```

0.2.3 客户端从新版服务获得全期离线凭证后，重启和日常运行都使用本机验签。升级时先重启发行端服务使其支持 v2 接口，再打开新版客户端和原有凭证。服务端核验旧签名、KEY 与设备席位后签发新凭证，保留既有到期日。

以下选项只调节兼容旧客户端的 v1 租约。v1 默认有效期为 24 小时，签发 4 小时后可刷新：

```powershell
python -m license_server --data-dir "$env:LOCALAPPDATA\LushiLicenseServer" serve --lease-seconds 3600 --refresh-seconds 900
```

v1 租约期限为 60 秒至 7 天，刷新间隔短于租约。v2 凭证期限由 KEY 的数据库到期时间确定。

**非回环地址不能绑定明文 HTTP。** 生产环境客户应连接有可信证书的 `https://` 地址。推荐用成熟反向代理终止 TLS、实施每个公网客户端的限流和连接限制，再转发到 `127.0.0.1:8766`。也支持显式 TLS：

```powershell
python -m license_server --data-dir "C:\ServerPrivate\LushiLicenseServer" serve --host 0.0.0.0 --port 8766 --tls-cert "C:\ServerPrivate\fullchain.pem" --tls-key "C:\ServerPrivate\tls-key.pem"
```

TLS 传输证书与授权 Ed25519 签名私钥是两套不同的密钥。不要使用跳过证书验证的客户端。

标准库 HTTP 后端适合受控的本地或反向代理后端，Python 官方并不建议把 `http.server` 当作完整生产 Web 平台。本实现增加了 16 KiB 请求体限制、10 秒连接超时、32 个并发工作线程、每 IP 默认每分钟 60 次请求限制，并禁用浏览器跨域请求；公网部署仍需反向代理的 TLS、头部大小、连接数和流量限制。[Python HTTP 服务文档](https://docs.python.org/3/library/http.server.html)

反向代理后，后端看到的来源是代理 IP，所以后端限流是代理总流量限制。需要同时在代理按真实客户端 IP 限流，并根据客户数量调整后端 `--requests-per-minute`。后端不信任传入的 `X-Forwarded-For`，也不提供 CORS 或浏览器管理页面。

## HTTP 接口与签名凭证

请求必须使用 `Content-Type: application/json`，普通 JSON POST，不能使用分块传输。响应包含 `Cache-Control: no-store`。只开放以下接口：

| 接口 | 输入 | 成功响应 |
| --- | --- | --- |
| `GET /health` | 无 | `{"status":"ok","protocol":1,"lease_versions":[1,2]}` |
| `POST /v1/activate` | `activation_code`、`device_id`、可选 `client_version` | `{"lease":{...}}` |
| `POST /v1/refresh` | `lease`、`device_id`、可选 `client_version` | `{"lease":{...}}` |
| `POST /v2/activate` | 同 v1 激活 | 签发绑定设备的全期离线凭证 |
| `POST /v2/refresh` | 旧短期租约或全期离线凭证、`device_id`、可选 `client_version` | 签发同 KEY、同席位的全期离线凭证 |

`device_id` 是客户端计算的稳定设备指纹的 64 位小写 SHA-256 十六进制串。服务器不接收原始硬件序列号。`client_version` 最长 64 字符，只接受字母、数字和 `._+-`。

租约封装：

```json
{
  "payload": "<base64url编码的UTF-8 JSON，无等号填充>",
  "signature": "<64字节Ed25519签名的base64url编码，无等号填充>"
}
```

签名字节就是解码后的 `payload` 原始字节。服务端 JSON 序列化采用 `sort_keys=True`、`ensure_ascii=False`、`separators=(",", ":")`，不允许非有限数或重复键。签名采用独立的 Ed25519 私钥；验证 API 见 [cryptography 官方文档](https://cryptography.io/en/latest/hazmat/primitives/asymmetric/ed25519/)。

解码后的字段：

| 字段 | 类型与含义 |
| --- | --- |
| `v` | 整数 `1` 表示短期租约，`2` 表示全期离线凭证 |
| `license_id` | 授权 UUID |
| `device_id` | 绑定设备 SHA-256 十六进制串 |
| `device_slot_id` | 本次设备名额的 UUID；重置后改变 |
| `issued_at` | 签发时间，UTC Unix 整数秒 |
| `refresh_after` | v1 建议在线刷新时间，v2 等于 KEY 到期时间，UTC Unix 整数秒 |
| `expires_at` | 当前凭证硬到期时间，UTC Unix 整数秒 |
| `license_expires_at` | 商业授权最终到期时间，UTC Unix 整数秒 |
| `plan` | 产品计划标识，如 `standard` |

v1 满足 `issued_at < refresh_after <= expires_at <= license_expires_at`。v2 满足 `issued_at < refresh_after == expires_at == license_expires_at`。客户端先用内置公钥验签，再核对版本、设备和时间。v2 日常运行不上报授权状态，达到 `expires_at` 时停止授权运行。

服务端接受签名有效但已过期的 v1 租约用于升级。KEY 仍有效、`device_id` 和 `device_slot_id` 与数据库相符时，换发 v2 凭证并保留绑定。

固定错误响应格式为 `{"code":"ERROR_CODE","message":"固定文案"}`，不回显激活码或请求正文：

| HTTP | code |
| --- | --- |
| 400 | `INVALID_REQUEST` |
| 401 | `INVALID_ACTIVATION_CODE`、`INVALID_LEASE` |
| 403 | `LICENSE_REVOKED`、`LICENSE_EXPIRED`、`DEVICE_RESET`、`DEVICE_MISMATCH`、`ORIGIN_NOT_ALLOWED` |
| 404 | `UNKNOWN_LICENSE`、`NOT_FOUND` |
| 409 | `DEVICE_LIMIT_REACHED` |
| 413 / 415 | `INVALID_REQUEST`（体积或媒体类型错误） |
| 429 | `RATE_LIMITED`，并带 `Retry-After: 60` |
| 503 | `STORAGE_BUSY` |
| 500 | `INTERNAL_ERROR` |

明确的撤销、最终到期和设备重置响应应使客户端清除旧授权。网络暂时不可用时，是否继续执行只由已验证租约的硬到期时间决定。

## 一致性、撤销和备份

SQLite 使用 WAL，设备名额的检查、分配、签名和审计在同一个 `BEGIN IMMEDIATE` 事务中完成，避免多个请求同时获得最后一个名额。签名失败会回滚分配。[SQLite 事务说明](https://www.sqlite.org/lang_transaction.html)

撤销或重置设备会立即影响后续激活及显式联网核验。已签发的凭证离线可用至签名中的 `expires_at`，对 v2 是 KEY 到期日。重置设备时应按这个期限考虑旧设备的剩余离线使用时间。

备份必须同时保存签名私钥与数据库。运行期间使用 SQLite backup API 做一致性数据库备份；或者先停止服务，再备份完整数据目录，包含可能存在的 WAL 文件。恢复后使用原公钥的客户才能正常验证新租约。丢失私钥后无法用原公钥继续签发；本版不含自动密钥轮换，需要通过可信客户端升级迁移新公钥。

`audit` 表只记录操作名、授权 ID、设备哈希和时间，不保存明文激活码、租约或游戏数据。HTTP 默认不输出原始访问日志，生产反向代理也应避免记录请求正文。

## 验证

```powershell
python -m pytest tests/test_license_server.py -q
```

测试使用临时数据库和临时私钥，覆盖真实 HTTP/TLS 请求、签名篡改、不同设备、旧凭证升级、关停服务后的离线重开、KEY 精确到期、撤销、设备重置、并发名额限制、管理员 CLI 与请求限流。
