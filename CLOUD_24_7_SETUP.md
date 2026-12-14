# 🌐 How to Run Your Bot 24/7 When Your Computer is Turned Off

If your bot runs only on your local laptop, **turning off your laptop cuts power to Python**, meaning the bot will pause until you turn it back on.

To make the bot run continuously for the next 7 days without needing your laptop powered on, you have **3 simple options**:

---

## ⚡ Option 1: Zero-Setup Trick (Keep Laptop Running with Screen & Lid Closed)
*Best if you don't want to create cloud accounts right now.*

You can configure Windows so your laptop **stays running 24/7 on charger even when the screen is dark and the lid is closed**:

1. **Keep running when lid is closed:**
   - Press `Win + R`, type `control`, and press Enter to open **Control Panel**.
   - Go to **Hardware and Sound** $\rightarrow$ **Power Options**.
   - In the left sidebar, click **"Choose what closing the lid does"**.
   - Under **"When I close the lid"**, set **"Plugged in"** to **"Do nothing"**.
   - Click **Save changes**.
2. **Prevent Windows from going to sleep:**
   - Open **Settings** $\rightarrow$ **System** $\rightarrow$ **Power & battery**.
   - Under **Screen and sleep**:
     - *When plugged in, turn off screen after:* **2 minutes** (saves battery/display).
     - *When plugged in, put my device to sleep after:* **Never**.
3. **Result:**
   - Leave your laptop plugged into its charger and close the lid.
   - The screen shuts off, cooling fans drop to near-silent, power consumption is negligible (~10W), and the background runner (`run_7day_test.py`) will wake up every morning at 08:55 IST automatically!

---

## ☁️ Option 2: Free 24/7 Cloud VPS (Oracle Cloud / AWS / Google Cloud)
*Recommended for true 100% independence — computer can be completely shut down.*

Cloud Virtual Private Servers (VPS) run in high-speed datacenters with 99.99% uptime.

### Recommended Free-Tier Providers:
- **Oracle Cloud (Always Free):** Offers 4 OCPUs and 24GB RAM (Ampere ARM) or 2 AMD micro VMs **100% free forever** with no time limit.
- **AWS Free Tier:** 750 hours/month of `t2.micro` or `t3.micro` free for 12 months.
- **Google Cloud Platform (GCP):** `e2-micro` VM is free forever under Always-Free limits.

### 3-Step Setup on Any Linux Cloud VM:
1. **Connect to your server via SSH:**
   ```bash
   ssh ubuntu@your-server-ip
   ```
2. **Install Docker:**
   ```bash
   curl -fsSL https://get.docker.com | sh
   sudo usermod -aG docker $USER
   ```
3. **Deploy this project:**
   Copy or git-clone this `trading` directory to the server, then run:
   ```bash
   docker compose up -d
   ```
   **That’s it!** Docker will run `run_7day_test.py` and `dashboard.py` in the background with `restart: always`. You can shut down your laptop, go on vacation, and access the dashboard from anywhere.

---

## 🚀 Option 3: 1-Click Container Cloud (Railway / Render / Fly.io)
*Fastest cloud setup with zero Linux server management.*

We have created [`Dockerfile`](file:///c:/Users/Dell/Desktop/projects/trading/Dockerfile) and [`docker-compose.yml`](file:///c:/Users/Dell/Desktop/projects/trading/docker-compose.yml) in your project workspace.

1. Create a free account at [Railway.app](https://railway.app) or [Render.com](https://render.com).
2. Push this `trading` directory to a private GitHub repository.
3. Click **"New Project" $\rightarrow$ "Deploy from GitHub repo"**.
4. Railway/Render will automatically detect the `Dockerfile`, build the environment, and launch:
   - Your **7-Day Autonomous Trading Bot** in the background.
   - Your **Live Streamlit Dashboard** on a secure public HTTPS link (e.g. `https://your-bot.up.railway.app`) that you can open on your iPhone/Android phone to check trades anytime!

---

## 📊 Summary Comparison

| Method | Cost | Laptop Can Be Off? | Setup Difficulty | Mobile Access |
| :--- | :---: | :---: | :---: | :---: |
| **Option 1: Windows "Lid Closed" Trick** | ₹0 | 🟡 Closed / Screen Off (Plugged in) | 1 min (Settings change) | Local network only |
| **Option 2: Free Cloud VPS (Oracle/AWS)** | ₹0 | 🟢 100% Off / Anywhere | 5 mins (SSH + Docker) | Open to your IP |
| **Option 3: Railway / Render.com** | Free / $5 | 🟢 100% Off / Anywhere | 3 mins (GitHub link) | Public HTTPS link on your phone |

