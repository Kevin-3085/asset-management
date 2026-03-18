import os
import sqlite3
import sys

# Change working directory to the project dir so app.py can import correctly and find db
sys.path.append(r"c:\Users\kevin\OneDrive\Desktop\asset_depreciation")
os.chdir(r"c:\Users\kevin\OneDrive\Desktop\asset_depreciation")

from app import app, DB_PATH

app.config['TESTING'] = True
client = app.test_client()

print("Starting tests...")
with app.app_context():
    # Cleanup any existing test user first
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM users WHERE username='otp_test_user'")
    conn.commit()
    conn.close()

    # 1. Registration
    print("\n--- Testing Registration ---")
    response = client.post('/register', data={
        'username': 'otp_test_user',
        'email': 'otp_test@example.com',
        'password': 'password123',
        'role': 'Employee'
    }, follow_redirects=True)
    print("Register Response Data:", [b for b in response.iter_encoded() if b"Registration successful" in b])

    # 2. Forgot Password
    print("\n--- Testing Forgot Password ---")
    response = client.post('/forgot_password', data={
        'email': 'otp_test@example.com'
    }, follow_redirects=True)
    
    # Extract the generated OTP from session
    otp = None
    with client.session_transaction() as sess:
        otp = sess.get("otp")
        print("Generated OTP in session:", otp)
        
    if not otp:
        print("FAILED: No OTP found in session!")
        sys.exit(1)

    # 3. Verify OTP
    print("\n--- Testing Verify OTP ---")
    response = client.post('/verify_otp', data={
        'otp': otp
    }, follow_redirects=True)
    
    with client.session_transaction() as sess:
        print("Session otp_verified flag:", sess.get("otp_verified"))

    # 4. Reset Password
    print("\n--- Testing Reset Password ---")
    response = client.post('/reset_password', data={
        'new_password': 'newpassword123',
        'confirm_password': 'newpassword123'
    }, follow_redirects=True)
    
    # 5. Try Login with new password
    print("\n--- Testing Login with New Password ---")
    response = client.post('/login', data={
        'username': 'otp_test_user',
        'password': 'newpassword123'
    }, follow_redirects=True)
    
    # Check if 'user' in session after login
    with client.session_transaction() as sess:
        loggedin = sess.get("user")
        print("Logged in user:", loggedin)
        if loggedin == 'otp_test_user':
            print("SUCCESS: Full OTP flow works!")
        else:
            print("FAILED: Could not log in with new password.")

    # Cleanup test user
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM users WHERE username='otp_test_user'")
    conn.commit()
    conn.close()
    print("Cleanup complete.")
