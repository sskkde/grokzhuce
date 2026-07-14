# Grok 批量注册工具

批量注册 Grok 账号并自动开启 NSFW 功能。

## 功能

- 自动创建临时邮箱并获取验证码
- 自动完成注册流程
- 自动开启 NSFW / Unhinged 模式
- 注册完成后自动清理临时邮箱
- 支持多线程并发注册
- 支持本地 Turnstile Solver 或 YesCaptcha

## 项目结构

```
.
├── grok.py                    # 主程序，批量注册入口
├── api_solver.py              # 本地 Turnstile 验证码解决器
├── browser_configs.py         # 浏览器指纹配置
├── db_results.py              # 验证结果存储
├── TurnstileSolver.bat        # Windows 下一键启动 Solver
├── .env.example               # 环境变量模板
├── requirements.txt           # Python 依赖
└── g/
    ├── email_service.py       # 临时邮箱服务（YYDS Mail）
    ├── turnstile_service.py   # Turnstile 验证服务
    ├── user_agreement_service.py
    └── nsfw_service.py        # NSFW 设置服务
```

## 依赖

- [YYDS Mail](https://vip.215.im/docs) - 托管式临时邮箱服务，仅需一个 API Key，域名自动从 `GET /v1/domains` 选取
- 本地 Turnstile Solver（内置 `api_solver.py`）或 [YesCaptcha](https://yescaptcha.com/)

## 安装

```bash
pip install -r requirements.txt
```

## 配置

复制环境变量模板并填写：

```bash
cp .env.example .env
```

### 环境变量

| 配置项 | 必填 | 说明 |
|--------|------|------|
| `YYDSMAIL_API_KEY` | 是 | YYDS Mail API Key（`AC-` 前缀），在 https://vip.215.im/api-keys 创建 |
| `YYDSMAIL_BASE_URL` | 否 | 自定义 API Base URL，默认 `https://maliapi.215.im/v1` |
| `YESCAPTCHA_KEY` | 否 | YesCaptcha API Key；不填则使用本地 Solver（`http://127.0.0.1:5072`） |

> 临时邮箱域名由程序自动从公开接口 `GET /v1/domains` 选取可用域名，无需手动配置。

`.env` 示例：

```env
YYDSMAIL_API_KEY=AC-your-api-key
YESCAPTCHA_KEY=
```

> `.env` 含敏感信息，已加入 `.gitignore`，请勿提交到仓库。

## 使用

### 1. 启动 Turnstile Solver（未配置 YesCaptcha 时）

Windows 可双击 `TurnstileSolver.bat`，或手动执行：

```bash
python api_solver.py --browser_type camoufox --thread 5 --debug
```

等待 Solver 就绪（默认监听 `http://127.0.0.1:5072`）。

若已配置 `YESCAPTCHA_KEY`，可跳过本步骤。

### 2. 运行注册程序

新开一个终端：

```bash
python grok.py
```

按提示输入：

- 并发数（默认 `8`）
- 注册数量（默认 `100`）

### 3. 输出

成功注册的 SSO Token 保存在：

```text
keys/grok_<时间戳>_<数量>.txt
```

## 输出示例

```text
============================================================
Grok 注册机
============================================================
[*] 正在初始化...
[+] 注册页可访问 (impersonate=chrome136)
[+] Action ID: 7f67aa61adfb0655899002808e1d443935b057c25b

并发数 (默认8): 8
注册数量 (默认100): 10
[*] 启动 8 个线程，目标 10 个
[*] 输出: keys/grok_20260714_190000_10.txt
[*] 开始注册: abc123@example.com
[✓] 注册成功: 1/10 | abc123@example.com | SSO: sso_xxx... | 平均: 5.2s | NSFW: ok
...
```

## 注意事项

1. 必须在 https://vip.215.im/api-keys 创建 API Key 并填入 `.env` 的 `YYDSMAIL_API_KEY`
2. 未配置 `YESCAPTCHA_KEY` 时，运行前必须先启动本地 Turnstile Solver
3. 仅供学习研究使用
