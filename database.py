import sqlite3

DB_PATH = "posts.db"


def post_exists(link: str) -> bool:
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT 1 FROM posts WHERE link = ?", (link,))
    exists = c.fetchone() is not None
    conn.close()
    return exists

def get_post_by_id(post_id: int):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT id, site, title, description, comment, link, parsed_at, read FROM posts WHERE id = ?", (post_id,))
    row = cur.fetchone()
    conn.close()
    return row

def get_post_by_link(link: str):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT * FROM posts WHERE link = ?", (link,))
    row = c.fetchone()
    conn.close()
    return row



def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    c.execute("""
        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            site TEXT,
            title TEXT,
            description TEXT,
            comment TEXT,
            link TEXT UNIQUE,
            parsed_at TEXT,
            read INTEGER DEFAULT 0
        )
    """)

    conn.commit()
    conn.close()

def get_unread_posts_by_site(site=None, return_grouped=False):
    """
    Если site указан → вернуть непрочитанные посты с этого сайта.
    Если return_grouped=True → вернуть список [(site, count)].
    """

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    # === режим группировки ===
    if return_grouped:
        c.execute("""
            SELECT site, COUNT(*)
            FROM posts
            WHERE read = 0
            GROUP BY site
            ORDER BY COUNT(*) DESC
        """)
        rows = c.fetchall()
        conn.close()
        return rows

    # === обычный режим: посты по конкретному сайту ===
    if site:
        c.execute("""
            SELECT id, site, title, description, comment, link, parsed_at, read
            FROM posts
            WHERE site = ? AND read = 0
            ORDER BY parsed_at DESC
        """, (site,))
    else:
        c.execute("""
            SELECT id, site, title, description, comment, link, parsed_at, read
            FROM posts
            WHERE read = 0
            ORDER BY parsed_at DESC
        """)

    rows = c.fetchall()
    conn.close()
    return rows


def save_post(site, title, description, comment, link, parsed_at):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    try:
        c.execute("""
            INSERT OR IGNORE INTO posts (site, title, description, comment, link, parsed_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (site, title, description, comment, link, parsed_at))
    except Exception as e:
        print("DB save error:", e)

    conn.commit()
    conn.close()


def mark_post_as_read(post_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    c.execute("UPDATE posts SET read = 1 WHERE id = ?", (post_id,))

    conn.commit()
    conn.close()