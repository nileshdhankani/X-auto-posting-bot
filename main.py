import os
import gspread
import pandas as pd
import requests
from requests_oauthlib import OAuth1Session
from datetime import datetime
import pytz
import json
import sys # <-- NEW IMPORT

# --- CORE SCHEDULING LOGIC ---

def get_next_post_to_send(sheet):
    """
    Reads the Google Sheet to find the single PENDING post with the smallest ID.
    This guarantees sequential and no-repeat posting.
    """
    try:
        # 1. Read all records
        data = sheet.get_all_records()
        df = pd.DataFrame(data)

        # 2. Convert ID to numeric and filter for PENDING posts
        df['ID'] = pd.to_numeric(df['ID'], errors='coerce')
        # Filter for PENDING status and sort by ID ascending to get the next one
        pending_posts = df[(df['Status'] == 'PENDING')].sort_values(by='ID', ascending=True)

        if pending_posts.empty:
            return None, None

        # 3. Get the very first post (the one with the smallest ID)
        next_post = pending_posts.iloc[0]

        # 4. Find the original row index in the sheet (for updating)
        # +2 accounts for 0-index in pandas and the header row in gspread
        original_row_index = next_post.name + 2

        return next_post, original_row_index

    except Exception as e:
        print(f"Error reading or processing sheet data: {e}", flush=True)
        return None, None


def post_tweet(tweet_text, CONSUMER_KEY, CONSUMER_SECRET, ACCESS_TOKEN, ACCESS_TOKEN_SECRET):
    """Authenticates and sends the post to the X API (Write operation)."""

    url = "https://api.twitter.com/2/tweets"

    # Set up the authenticated session using OAuth 1.0a
    oauth = OAuth1Session(
        CONSUMER_KEY,
        client_secret=CONSUMER_SECRET,
        resource_owner_key=ACCESS_TOKEN,
        resource_owner_secret=ACCESS_TOKEN_SECRET
    )

    payload = {"text": tweet_text}

    try:
        response = oauth.post(url, json=payload)

        if response.status_code == 201:
            tweet_data = response.json()
            return tweet_data['data']['id'], None  # Success: return Tweet ID
        else:
            # Handle API errors
            try:
                error_msg = response.json().get('detail', response.text)
            except:
                error_msg = response.text
                
            return None, f"ERROR: {response.status_code} - {error_msg}"

    except Exception as e:
        return None, f"CRITICAL X API ERROR: {e}"


def run_scheduler_logic(gc, SPREADSHEET_KEY, SHEET_TITLE, TIMEZONE, X_KEYS):
    """Encapsulates the core logic, accepting all dependencies."""
    
    # Unpack X API keys
    CONSUMER_KEY, CONSUMER_SECRET, ACCESS_TOKEN, ACCESS_TOKEN_SECRET = X_KEYS

    try:
        # 1. Connect to the sheet
        print(f"--- STARTING RUN ---", flush=True) # <-- FLUSH
        print(f"Connecting to sheet with key: {SPREADSHEET_KEY}", flush=True) # <-- FLUSH
        sh = gc.open_by_key(SPREADSHEET_KEY)
        sheet = sh.worksheet(SHEET_TITLE)

        # 2. Get the next sequential post to send
        post_data, row_index = get_next_post_to_send(sheet)

        if post_data is None:
            print("💤 No pending posts in queue. Script finishing.", flush=True) # <-- FLUSH
            return

        # 3. Post the tweet
        tweet_text = post_data['Content']
        print(f"-> Attempting post for ID {post_data['ID']}: {tweet_text[:50]}...", flush=True) # <-- FLUSH
        tweet_id, error_message = post_tweet(tweet_text, CONSUMER_KEY, CONSUMER_SECRET, ACCESS_TOKEN, ACCESS_TOKEN_SECRET)

        # 4. Update the sheet based on the result
        status_col = sheet.find('Status').col
        tweet_id_col = sheet.find('Tweet_ID').col
        posted_time_col = sheet.find('Posted_Time').col

        now_local = datetime.now(pytz.timezone(TIMEZONE)).strftime("%Y-%m-%d %H:%M:%S")

        if error_message:
            print(f"❌ POST FAILED: {error_message}", file=sys.stderr, flush=True) # <-- FORCE TO ERROR STREAM
            sheet.update_cell(row_index, status_col, f"FAILED: {error_message[:40]}")
        else:
            print(f"✅ Post ID {post_data['ID']} posted successfully. Tweet ID: {tweet_id}", flush=True) # <-- FLUSH
            sheet.update_cell(row_index, status_col, 'POSTED')
            sheet.update_cell(row_index, tweet_id_col, tweet_id)
            sheet.update_cell(row_index, posted_time_col, now_local)
        
        print("--- RUN COMPLETE ---", flush=True) # <-- FLUSH

    except gspread.exceptions.SpreadsheetNotFound:
        print(f"FATAL: Spreadsheet '{SPREADSHEET_KEY}' not found or sheet '{SHEET_TITLE}' missing. Check permissions.", file=sys.stderr, flush=True)
    except Exception as e:
        print(f"An unexpected error occurred in run_scheduler_logic: {e}", file=sys.stderr, flush=True)


# --- CLOUD RUN ENTRY POINT ---

def main(request=None):
    """
    Reads configuration from secure environment variables and starts the scheduler.
    This is the function that Cloud Run will call.
    """
    try:
        # Load all secure environment variables
        CONSUMER_KEY = os.environ.get("CONSUMER_KEY")
        CONSUMER_SECRET = os.environ.get("CONSUMER_SECRET")
        ACCESS_TOKEN = os.environ.get("ACCESS_TOKEN")
        ACCESS_TOKEN_SECRET = os.environ.get("ACCESS_TOKEN_SECRET")
        
        SERVICE_ACCOUNT_JSON_RAW = os.environ.get("SERVICE_ACCOUNT_JSON_RAW")
        SPREADSHEET_KEY = os.environ.get("SPREADSHEET_KEY")
        SHEET_TITLE = os.environ.get("SHEET_TITLE")
        TIMEZONE = os.environ.get("TIMEZONE")

        # Check for missing keys (critical for deployment success)
        if not all([CONSUMER_KEY, ACCESS_TOKEN, SERVICE_ACCOUNT_JSON_RAW, SPREADSHEET_KEY]):
            missing = [k for k, v in locals().items() if ('KEY' in k or 'TOKEN' in k) and not v]
            print(f"FATAL CONFIG: Missing critical keys. Check Cloud Run Env Vars: {missing}", file=sys.stderr) # <-- FORCE TO ERROR STREAM
            return f"Configuration Error: Missing keys {missing}", 500

        # Authenticate Google Sheets
        service_account_dict = json.loads(SERVICE_ACCOUNT_JSON_RAW)
        gc = gspread.service_account_from_dict(service_account_dict)
        print("✅ Google Sheets authenticated via environment variables.", flush=True) # <-- FORCE FLUSH
        
        X_KEYS = (CONSUMER_KEY, CONSUMER_SECRET, ACCESS_TOKEN, ACCESS_TOKEN_SECRET)

        # Run the core logic
        run_scheduler_logic(gc, SPREADSHEET_KEY, SHEET_TITLE, TIMEZONE, X_KEYS)
        
        return 'Scheduler run complete.', 200

    except ValueError as ve:
        print(f"Configuration/JSON Error: {ve}", file=sys.stderr)
        return f"Configuration Error: {ve}", 500
        
    except Exception as e:
        print(f"Execution Error: {e}", file=sys.stderr)
        return f"Execution failed: {e}", 500
