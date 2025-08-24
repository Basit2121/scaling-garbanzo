# Binance Spot Trading Bot

A high-risk, high-reward automated trading bot for Binance spot markets that uses volatility scanning and technical indicators to identify trading opportunities.

## What This Bot Does

### Strategy Overview
- **Scanning**: Every 4 hours, scans a predefined universe of cryptocurrencies to find the top 3 most volatile coins by 24h price change
- **Entry Conditions**: For selected coins, checks every minute for:
  - RSI(14) on 5-minute charts < 30 (oversold condition)
  - Current price > EMA50 on 1-minute charts (uptrend)
  - Volume spike in last 3 candles > 2x average volume (last 20 candles)
- **Position Management**: 
  - Takes 15% of account USDT per trade
  - Take Profit: +5%
  - Stop Loss: -3%
  - Trailing stop to breakeven when +3% reached
  - Maximum hold time: 2 hours
  - Maximum 10 trades per day

### Supported Cryptocurrencies
The bot trades from this predefined universe:
- SOLUSDT, AVAXUSDT, DOGEUSDT, PEPEUSDT, SHIBUSDT
- APTUSDT, OPUSDT, ARBUSDT

## Setup Instructions

### 1. Install Dependencies
```bash
pip install python-binance numpy
```

### 2. Get Binance API Credentials
1. Log into your Binance account
2. Go to API Management
3. Create a new API key
4. Enable spot trading permissions
5. **Important**: For live trading, also enable futures trading if needed

### 3. Configure the Bot
Edit `main.py` and update these lines:
```python
API_KEY = "your_api_key_here"
API_SECRET = "your_api_secret_here"
```

### 4. Test Mode vs Live Trading
- **Test Mode** (default): Set `TEST_MODE = True` - simulates trades without placing real orders
- **Live Trading**: Set `TEST_MODE = False` - places actual trades on Binance

### 5. Adjust Trading Parameters
Modify these settings in `main.py`:
```python
POSITION_SIZE_PCT = 0.15      # 15% of account per trade
TP_PCT = 0.05                 # 5% take profit
SL_PCT = 0.03                 # 3% stop loss
MAX_TRADES_PER_DAY = 10       # Maximum trades per day
```

### 6. Set Account Balance
If the bot can't fetch your balance via API, set it manually:
```python
ACCOUNT_USDT = 100.0  # Your USDT balance
```

## Running the Bot

### Start the Bot
```bash
python main.py
```

### Stop the Bot
Press `Ctrl+C` to stop the bot safely.

## How It Works

1. **Initialization**: Connects to Binance, checks connectivity
2. **Volatility Scan**: Every 4 hours, finds top 3 volatile coins
3. **Entry Monitoring**: Every minute, checks entry conditions for selected coins
4. **Trade Execution**: Places market buy orders when all conditions are met
5. **Position Management**: Monitors positions for exit conditions (TP, SL, RSI, time limit)
6. **Logging**: Records all events to `bot_events.jsonl` for analysis

## Risk Warning

⚠️ **This is a high-risk trading strategy:**
- Uses leverage through position sizing
- Trades volatile cryptocurrencies
- May result in significant losses
- Only trade with money you can afford to lose
- Test thoroughly in test mode before live trading

## Monitoring & Logs

The bot logs all events to `bot_events.jsonl` including:
- Entry/exit decisions
- Market conditions
- Trade results
- Errors and connectivity issues

## Customization

### Add More Cryptocurrencies
Edit the `SYMBOLS_UNIVERSE` list in `main.py`

### Change Timeframes
Modify these intervals:
- `SCAN_INTERVAL_SECONDS`: How often to scan for volatile coins
- `MONITOR_INTERVAL_SECONDS`: How often to check entry conditions
- `MAX_HOLD_SECONDS`: Maximum time to hold a position

### Adjust Technical Indicators
- `RSI_PERIOD`: RSI calculation period (default: 14)
- `EMA_PERIOD`: EMA calculation period (default: 50)
- `VOLUME_AVG_PERIOD`: Volume average period (default: 20)

## Troubleshooting

### Common Issues
1. **API Connection Errors**: Check your API key/secret and internet connection
2. **Rate Limiting**: The bot includes retry logic for API calls
3. **Insufficient Balance**: Ensure you have enough USDT in your account
4. **Symbol Not Found**: Verify the trading pairs exist on Binance

### Debug Mode
Set `LOG_LEVEL = logging.DEBUG` for detailed logging information.

## Disclaimer

This bot is for educational purposes only. Trading cryptocurrencies involves substantial risk of loss. The authors are not responsible for any financial losses incurred from using this software. Always test thoroughly and understand the risks before live trading.
