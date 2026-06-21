import os
import re
import sys
import json
import hashlib
import hmac
import requests
from datetime import datetime, timedelta
from bs4 import BeautifulSoup
from pymongo import MongoClient

def get_target_date_strings():
    mongo_uri = os.getenv("MONGODB_URI")
    if not mongo_uri:
        print("CRITICAL ERROR: MONGODB_URI environment variable is missing.")
        sys.exit(1)
        
    client = MongoClient(mongo_uri)
    db = client.get_default_database()
    meta_collection = db["scraper_metadata"]

    # 1. Fetch tracking state marker from Atlas
    record = meta_collection.find_one({"_id": "last_run"})
    if not record:
        # UPDATED: Set initial baseline coordinate to Jan 1, 2026
        # The script will increment this by 1 day and pick up starting from 2026-01-02.
        # To strictly scrape 2026-01-01 on the first run, initialize as 2025-12-31.
        last_date_str = "2025-12-31"
        meta_collection.insert_one({"_id": "last_run", "date": last_date_str})
        print(f"Initialized scraper metadata document with baseline anchor: {last_date_str}")
    else:
        last_date_str = record["date"]

    # 2. Add calendar offset increment calculation matrix row
    last_date = datetime.strptime(last_date_str, "%Y-%m-%d")
    target_date = last_date + timedelta(days=1)
    
    url_date = target_date.strftime("%Y-%m-%d")
    title_date = f"{target_date.strftime('%B')} {int(target_date.strftime('%d'))}, {target_date.strftime('%Y')} Current Affairs"
    
    client.close()
    return url_date, title_date

def update_db_tracker(url_date):
    mongo_uri = os.getenv("MONGODB_URI")
    client = MongoClient(mongo_uri)
    db = client.get_default_database()
    db["scraper_metadata"].update_one({"_id": "last_run"}, {"$set": {"date": url_date}})
    client.close()
    print(f"State successfully incremented to: {url_date} in MongoDB cluster metadata.")

def generate_admin_token(admin_id, password, secret):
    message = f"{admin_id}:{password}".encode('utf-8')
    return hmac.new(secret.encode('utf-8'), message, hashlib.sha256).hexdigest()

def scrape_and_publish():
    app_url = os.getenv("APP_URL", "http://localhost:3000")
    admin_id = os.getenv("ADMIN_ID")
    admin_password = os.getenv("ADMIN_PASSWORD")
    admin_secret = os.getenv("ADMIN_SESSION_SECRET", "local-dev-secret")
    
    if not admin_id or not admin_password:
        print("CRITICAL ERROR: Missing authentication verification credentials.")
        sys.exit(1)
        
    url_date, title_date = get_target_date_strings()
    target_url = f"https://www.indiabix.com/current-affairs/{url_date}/"
    
    print(f"Attempting synchronization pass for date string row: {url_date}")
    print(f"Targeting external IndiaBIX endpoint link: {target_url}")
    
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    response = requests.get(target_url, headers=headers)
    
    if response.status_code == 404:
        print(f"⏸ Stop: 404 Target Not Found. IndiaBIX has not published data for {url_date} yet. Will retry this date tomorrow.")
        return
        
    response.raise_for_status()
    
    if "No questions found" in response.text or "Exercise :" not in response.text:
        print(f"⏸ Stop: Empty layout template page validation hit for {url_date}. Standing down.")
        return

    soup = BeautifulSoup(response.text, 'lxml')
    containers = soup.find_all('div', class_='bix-div-container')
    
    if not containers:
        print(f"⏸ Stop: Failed parsing layout tokens or structure matching fields for {url_date}.")
        return
        
    questions_list = []
    answer_map = {'A': 0, 'B': 1, 'C': 2, 'D': 3}
    tags_set = set(["Current Affairs"])
    
    for container in containers:
        try:
            ans_input = container.find('input', class_='jq-hdnakq')
            q_id = f"q_{ans_input['id'].split('_')[-1]}" if ans_input else f"q_{len(questions_list)+1}"
            
            q_txt_div = container.find('div', class_='bix-td-qtxt')
            if not q_txt_div:
                continue
            question_text = q_txt_div.get_text(strip=True)
            
            options_array = []
            opt_rows = container.find_all('div', class_='bix-opt-row')
            for row in opt_rows:
                val_div = row.find('div', class_='bix-td-option-val')
                if val_div:
                    options_array.append(val_div.get_text(strip=True))
            
            raw_answer_letter = ans_input['value'].strip() if ans_input else "A"
            answer_index = answer_map.get(raw_answer_letter, 0)
            
            desc_div = container.find('div', class_='bix-ans-description')
            explanation_text = desc_div.get_text(strip=True) if desc_div else ""
            explanation_text = re.sub(r'\s+', ' ', explanation_text)
            
            cat_link = container.find('a', class_='text-link')
            q_category = cat_link.get_text(strip=True) if cat_link else "General"
            tags_set.add(q_category)
            
            questions_list.append({
                "id": q_id,
                "question": question_text,
                "options": options_array,
                "correctAnswerIndex": answer_index,
                "explanation": explanation_text,
                "category": q_category
            })
        except Exception:
            continue

    payload = {
        "id": f"quiz_{url_date.replace('-', '_')}",
        "title": title_date,
        "description": f"Practice questions for events on {url_date}.",
        "category": "Current Affairs",
        "tags": list(tags_set),
        "totalQuestions": len(questions_list),
        "createdAt": f"{url_date}T00:00:00.000Z",
        "questions": questions_list
    }
    
    token = generate_admin_token(admin_id, admin_password, admin_secret)
    api_endpoint = f"{app_url.rstrip('/')}/api/sets"
    
    api_headers = {
        "Content-Type": "application/json",
        "x-admin-token": token
    }
    
    print(f"Posting generated payload mapping blocks directly to endpoint: {api_endpoint}")
    api_response = requests.post(api_endpoint, json=payload, headers=api_headers)
    print(f"Server Routing Response Status: {api_response.status_code} - {api_response.text}")
    
    if api_response.status_code == 200:
        update_db_tracker(url_date)
    else:
        print("❌ Sync halted: The API endpoint rejected the payload structure.")

if __name__ == "__main__":
    scrape_and_publish()