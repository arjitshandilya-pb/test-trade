#!/bin/bash
set -e

mkdir -p data/market_history data/backtest_results data/candles logs

echo "🚀 Starting NSE Options Bot & Dashboard in Docker..."

# Initialize SQLite database if needed
python -c "import paper_broker_mcp; paper_broker_mcp._init_db()"

# Start the 7-day autonomous trading runner in the background
echo "📈 Launching Autonomous Runner (run_7day_test.py)..."
python -u run_7day_test.py >> logs/runner_stdout.log 2>&1 &
RUNNER_PID=$!

trap 'echo "🛑 Stopping runner..."; kill $RUNNER_PID 2>/dev/null || true; exit 0' SIGTERM SIGINT

PORT="${PORT:-8501}"
echo "📊 Launching Streamlit Dashboard on port $PORT..."
exec streamlit run dashboard.py --server.port="$PORT" --server.address=0.0.0.0
