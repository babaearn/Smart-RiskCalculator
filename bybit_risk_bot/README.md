# Bybit Risk Calculator Bot

Smart position sizing & trade management bot for Bybit, via Telegram.

## Quick Start

### 1. Clone & Configure
```bash
cp .env.example .env
# Fill in your values in .env
```

### 2. .env Setup
```env
TELEGRAM_BOT_TOKEN=your_bot_token
BYBIT_API_KEY=your_api_key
BYBIT_API_SECRET=your_api_secret
BYBIT_TESTNET=true          # Switch to false for mainnet
ALLOWED_USER_ID=your_tg_id  # Get from @userinfobot
```

### 3. Run Locally
```bash
pip install -r requirements.txt
python bot.py
```

### 4. Run Phase 2 Mini App (Bybit-only)
```bash
pip install -r requirements.txt
python miniapp_api.py
```

Open:
- `http://localhost:8080/` (Mini App UI)
- `http://localhost:8080/docs` (API docs)

The UI supports 3 switchable design modes and click-based trade management.

---

## Railway Deployment

1. Push to GitHub
2. New Railway project → Deploy from GitHub
3. Set environment variables in Railway dashboard
4. Railway will use the `Dockerfile` automatically

**BOTDEVCHECKLIST:**
- ✅ `requirements.txt` in root
- ✅ `Dockerfile` (not Nixpacks)
- ✅ No `DATABASE_URL` needed (uses `storage.json`)

---

## Command Reference

### Settings
| Command | Description |
|---|---|
| `/set amount 1000` | Set account size |
| `/set risk 1` | Set default risk % |
| `/fix futures` | Trade futures (default) |
| `/fix spot` | Trade spot |
| `/account` | Show all settings |
| `/miniapp` | Open click-based Mini App |

### Signal (Full)
```
/signal BTC long M SB1 2
/signal ETH short L 3200 SB0.5 1
/signal BTC long M SB1 1+2     ← split TP: 50% at 1:1, rest at 1:2
/signal BTC long M SB1         ← SL only, no TP (asks confirmation)
```

### Shortkeys (Fast Entry)
```
btc l11       → BTC LONG  Market SB1% RR1:1
btc s22       → BTC SHORT Market SB2% RR1:2
eth l12       → ETH LONG  Market SB1% RR1:2
btc l0.5 2    → BTC LONG  Market SB0.5% RR1:2  (space for decimal)
sol s1 1+2    → SOL SHORT Market SB1% split TP
```

### Position Management
```
/01 BE        → Move SL to break-even
/01 BE+5      → Move SL to entry +0.5%
/01 TP50      → Close 50% of position
/01 close     → Close 100% of position
/01 info      → Show live P&L, SL, TP
```

### Edit
```
/edit 01 sb1      → Recalculate SL to 1% buffer
/edit 01 tp96900  → Move TP to $96,900
/edit 01 sl94000  → Move SL to $94,000
```

---

## Risk Math

```
Risk $   = Account × Risk%
SL dist  = Entry × SB% (above entry for short, below for long)
Qty      = Risk $ ÷ SL distance
Leverage = Auto-calculated (conservative)
TP       = Entry ± (SL distance × R:R)
```

---

## File Structure
```
bybit_risk_bot/
├── bot.py              ← Entry point
├── config.py           ← Settings + storage
├── bybit_client.py     ← Bybit API wrapper
├── risk_calculator.py  ← Position size math
├── parser.py           ← Signal & shortkey parser
├── commands/
│   ├── signal.py       ← /signal handler
│   ├── manage.py       ← /01 BE, close etc
│   ├── settings.py     ← /set, /fix, /account
│   └── edit.py         ← /edit handler
├── storage.json        ← Auto-created on first run
├── requirements.txt
├── Dockerfile
└── .env.example
```
