import sqlite3
import os

db_path = os.path.join(os.path.dirname(__file__), 'asset_depreciation.db')
conn = sqlite3.connect(db_path)
conn.execute("UPDATE users SET role='Admin'")
conn.commit()
conn.close()
print("All users updated to Admin successfully!")
