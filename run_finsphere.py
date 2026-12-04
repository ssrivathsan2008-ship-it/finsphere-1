"""
FinSphere AI - Easy Launcher Script
Executes `streamlit run finsphere/app.py`
"""

import subprocess
import sys
import os

if __name__ == "__main__":
    current_dir = os.path.dirname(os.path.abspath(__file__))
    app_path = os.path.join(current_dir, "finsphere", "app.py")
    cmd = [sys.executable, "-m", "streamlit", "run", app_path]
    print(f"Launching FinSphere AI via: {' '.join(cmd)}")
    subprocess.run(cmd)
