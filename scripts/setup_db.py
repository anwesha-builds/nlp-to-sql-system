"""
setup_db.py
============
Creates and seeds the SQLite database (test.db) to exactly match the
schema defined in app/data/schema_metadata.json.

Table creation order (respects FK dependencies):
  1. users            – no foreign keys
  2. restaurants      – no foreign keys
  3. menu_categories  – FK → restaurants
  4. menu_items       – FK → restaurants, menu_categories
  5. orders           – FK → users, restaurants
  6. order_items      – FK → orders, menu_items
  7. payments         – FK → orders

Foreign key handling:
  - SQLite FK enforcement is OFF by default; we enable it with PRAGMA.
  - Every child table is created AFTER its parent table.
  - All FK column values in seed data are guaranteed to reference
    existing parent rows.

Sample data strategy:
  - 10 users  (mix of roles, active/inactive)
  - 5  restaurants (different cities & cuisines)
  - 15 menu categories (3 per restaurant)
  - 30 menu items (6 per restaurant, veg & non-veg, varied prices)
  - 20 orders (spread across users/restaurants, varied statuses/dates)
  - 40 order_items (2 items per order on average)
  - 18 payments (one per delivered/confirmed order, some FAILED for cancelled)

This supports: JOINs, aggregations, revenue analytics, ranking queries,
date filtering, and multi-table queries out of the box.
"""

from app.db.engine import engine
from sqlalchemy import text

# ---------------------------------------------------------------------------
# DDL – table definitions
# ---------------------------------------------------------------------------

DDL = [
    # 1. users
    """
    CREATE TABLE IF NOT EXISTS users (
        user_id     INTEGER PRIMARY KEY,
        full_name   TEXT    NOT NULL,
        email       TEXT    NOT NULL UNIQUE,
        phone       TEXT    NOT NULL,
        user_role   TEXT    NOT NULL DEFAULT 'customer',
        is_active   INTEGER NOT NULL DEFAULT 1,
        created_at  TEXT    NOT NULL
    )
    """,

    # 2. restaurants
    """
    CREATE TABLE IF NOT EXISTS restaurants (
        restaurant_id   INTEGER PRIMARY KEY,
        restaurant_name TEXT    NOT NULL,
        cuisine_type    TEXT,
        city            TEXT    NOT NULL,
        rating_avg      REAL,
        total_ratings   INTEGER NOT NULL DEFAULT 0,
        is_open         INTEGER NOT NULL DEFAULT 1
    )
    """,

    # 3. menu_categories  (FK → restaurants)
    """
    CREATE TABLE IF NOT EXISTS menu_categories (
        category_id   INTEGER PRIMARY KEY,
        restaurant_id INTEGER NOT NULL,
        category_name TEXT    NOT NULL,
        FOREIGN KEY (restaurant_id) REFERENCES restaurants(restaurant_id)
    )
    """,

    # 4. menu_items  (FK → restaurants, menu_categories)
    """
    CREATE TABLE IF NOT EXISTS menu_items (
        menu_item_id     INTEGER PRIMARY KEY,
        restaurant_id    INTEGER NOT NULL,
        category_id      INTEGER,
        item_name        TEXT    NOT NULL,
        item_description TEXT,
        price            REAL    NOT NULL,
        is_veg           INTEGER,
        calories         INTEGER,
        FOREIGN KEY (restaurant_id) REFERENCES restaurants(restaurant_id),
        FOREIGN KEY (category_id)   REFERENCES menu_categories(category_id)
    )
    """,

    # 5. orders  (FK → users, restaurants)
    """
    CREATE TABLE IF NOT EXISTS orders (
        order_id        INTEGER PRIMARY KEY,
        user_id         INTEGER NOT NULL,
        restaurant_id   INTEGER NOT NULL,
        order_status    TEXT    NOT NULL,
        payment_status  TEXT    NOT NULL,
        subtotal_amount REAL    NOT NULL,
        delivery_fee    REAL    NOT NULL DEFAULT 40.0,
        discount_amount REAL    NOT NULL DEFAULT 0.0,
        total_amount    REAL    NOT NULL,
        order_timestamp TEXT    NOT NULL,
        FOREIGN KEY (user_id)       REFERENCES users(user_id),
        FOREIGN KEY (restaurant_id) REFERENCES restaurants(restaurant_id)
    )
    """,

    # 6. order_items  (FK → orders, menu_items)
    """
    CREATE TABLE IF NOT EXISTS order_items (
        order_item_id INTEGER PRIMARY KEY,
        order_id      INTEGER NOT NULL,
        menu_item_id  INTEGER NOT NULL,
        quantity      INTEGER NOT NULL DEFAULT 1,
        unit_price    REAL    NOT NULL,
        item_total    REAL    NOT NULL,
        FOREIGN KEY (order_id)     REFERENCES orders(order_id),
        FOREIGN KEY (menu_item_id) REFERENCES menu_items(menu_item_id)
    )
    """,

    # 7. payments  (FK → orders)
    """
    CREATE TABLE IF NOT EXISTS payments (
        payment_id     INTEGER PRIMARY KEY,
        order_id       INTEGER NOT NULL,
        payment_method TEXT    NOT NULL,
        amount         REAL    NOT NULL,
        payment_status TEXT    NOT NULL,
        FOREIGN KEY (order_id) REFERENCES orders(order_id)
    )
    """,
]

# ---------------------------------------------------------------------------
# Seed data
# ---------------------------------------------------------------------------

USERS = """
INSERT INTO users (user_id, full_name, email, phone, user_role, is_active, created_at) VALUES
  (1,  'Rahul Sharma',   'rahul@gmail.com',   '9876543210', 'customer', 1, '2025-01-10 11:30:00'),
  (2,  'Priya Verma',    'priya@gmail.com',   '9876543211', 'customer', 1, '2025-02-14 09:00:00'),
  (3,  'Amit Singh',     'amit@gmail.com',    '9876543212', 'customer', 1, '2025-03-05 14:20:00'),
  (4,  'Sneha Patel',    'sneha@gmail.com',   '9876543213', 'customer', 1, '2025-03-22 16:45:00'),
  (5,  'Vikram Nair',    'vikram@gmail.com',  '9876543214', 'customer', 1, '2025-04-01 10:10:00'),
  (6,  'Ananya Rao',     'ananya@gmail.com',  '9876543215', 'customer', 0, '2025-04-15 08:30:00'),
  (7,  'Rohit Gupta',    'rohit@gmail.com',   '9876543216', 'customer', 1, '2025-05-20 13:00:00'),
  (8,  'Meera Iyer',     'meera@gmail.com',   '9876543217', 'customer', 1, '2025-06-11 17:55:00'),
  (9,  'Admin User',     'admin@platform.com','9000000001', 'admin',    1, '2025-01-01 00:00:00'),
  (10, 'Support Staff',  'support@platform.com','9000000002','support', 1, '2025-01-01 00:00:00')
"""

RESTAURANTS = """
INSERT INTO restaurants (restaurant_id, restaurant_name, cuisine_type, city, rating_avg, total_ratings, is_open) VALUES
  (101, 'Pizza Hub',        'Italian',      'Mumbai', 4.5, 1200, 1),
  (102, 'Spice Garden',     'North Indian', 'Delhi',  4.2,  890, 1),
  (103, 'Dragon Wok',       'Chinese',      'Mumbai', 4.0,  560, 1),
  (104, 'Biryani Palace',   'Hyderabadi',   'Pune',   4.7, 2100, 1),
  (105, 'The Burger Shack', 'American',     'Delhi',  3.9,  430, 0)
"""

MENU_CATEGORIES = """
INSERT INTO menu_categories (category_id, restaurant_id, category_name) VALUES
  (1,  101, 'Starters'),
  (2,  101, 'Main Course'),
  (3,  101, 'Desserts'),
  (4,  102, 'Starters'),
  (5,  102, 'Main Course'),
  (6,  102, 'Breads'),
  (7,  103, 'Soups'),
  (8,  103, 'Main Course'),
  (9,  103, 'Noodles & Rice'),
  (10, 104, 'Starters'),
  (11, 104, 'Biryani'),
  (12, 104, 'Desserts'),
  (13, 105, 'Burgers'),
  (14, 105, 'Sides'),
  (15, 105, 'Beverages')
"""

MENU_ITEMS = """
INSERT INTO menu_items (menu_item_id, restaurant_id, category_id, item_name, item_description, price, is_veg, calories) VALUES
  (1,  101, 1,  'Garlic Bread',         'Toasted bread with garlic butter',           99.0,  1, 250),
  (2,  101, 2,  'Margherita Pizza',     'Classic cheese pizza with fresh basil',      299.0, 1, 700),
  (3,  101, 2,  'Pepperoni Pizza',      'Loaded with pepperoni and mozzarella',       399.0, 0, 900),
  (4,  101, 3,  'Tiramisu',             'Italian coffee dessert',                     199.0, 1, 450),
  (5,  101, 1,  'Bruschetta',           'Tomato and basil on toasted bread',          129.0, 1, 200),
  (6,  101, 2,  'Pasta Arrabbiata',     'Penne in spicy tomato sauce',               249.0, 1, 600),

  (7,  102, 4,  'Paneer Tikka',         'Marinated cottage cheese grilled in tandoor',299.0, 1, 500),
  (8,  102, 5,  'Dal Makhani',          'Slow-cooked black lentils in cream',         249.0, 1, 450),
  (9,  102, 5,  'Chicken Curry',        'Traditional North Indian chicken curry',     349.0, 0, 650),
  (10, 102, 6,  'Butter Naan',          'Soft leavened bread with butter',            49.0, 1, 180),
  (11, 102, 4,  'Samosa (2 pcs)',        'Crispy fried pastry with potato filling',    79.0, 1, 300),
  (12, 102, 5,  'Palak Paneer',         'Cottage cheese in spinach gravy',            269.0, 1, 420),

  (13, 103, 7,  'Hot & Sour Soup',      'Classic Chinese spicy sour soup',            149.0, 0, 200),
  (14, 103, 8,  'Kung Pao Chicken',     'Spicy stir-fried chicken with peanuts',      379.0, 0, 700),
  (15, 103, 9,  'Veg Fried Rice',       'Wok-tossed rice with vegetables',            229.0, 1, 550),
  (16, 103, 8,  'Chilli Paneer',        'Indo-Chinese paneer in spicy sauce',         299.0, 1, 480),
  (17, 103, 9,  'Hakka Noodles',        'Stir-fried noodles with veggies',            249.0, 1, 520),
  (18, 103, 7,  'Sweet Corn Soup',      'Creamy sweet corn vegetable soup',           129.0, 1, 180),

  (19, 104, 10, 'Mirchi ka Salan',      'Hyderabadi green chilli curry',              199.0, 1, 300),
  (20, 104, 11, 'Chicken Biryani',      'Slow-cooked aromatic chicken biryani',       449.0, 0, 900),
  (21, 104, 11, 'Veg Biryani',          'Fragrant basmati rice with mixed veggies',   349.0, 1, 750),
  (22, 104, 12, 'Double Ka Meetha',     'Hyderabadi bread pudding dessert',           149.0, 1, 400),
  (23, 104, 10, 'Haleem',               'Slow-cooked mutton and lentil stew',         399.0, 0, 700),
  (24, 104, 11, 'Mutton Biryani',       'Royal slow-cooked mutton biryani',           549.0, 0, 1000),

  (25, 105, 13, 'Classic Burger',       'Beef patty with lettuce, tomato, cheese',    299.0, 0, 650),
  (26, 105, 13, 'Veg Burger',           'Crispy veggie patty with fries',             199.0, 1, 500),
  (27, 105, 14, 'Loaded Fries',         'Fries with cheese sauce and jalapenos',      149.0, 1, 450),
  (28, 105, 15, 'Cold Coffee',          'Chilled blended coffee with ice cream',       99.0, 1, 300),
  (29, 105, 13, 'Chicken Zinger',       'Spicy crispy chicken burger',               349.0, 0, 800),
  (30, 105, 14, 'Onion Rings',          'Crispy golden onion rings',                  129.0, 1, 350)
"""

ORDERS = """
INSERT INTO orders (order_id, user_id, restaurant_id, order_status, payment_status, subtotal_amount, delivery_fee, discount_amount, total_amount, order_timestamp) VALUES
  (5001, 1, 101, 'delivered',       'paid',     598.0, 40.0,  50.0,  588.0, '2026-01-05 19:30:00'),
  (5002, 2, 102, 'delivered',       'paid',     647.0, 40.0,   0.0,  687.0, '2026-01-10 20:00:00'),
  (5003, 3, 103, 'delivered',       'paid',     628.0, 40.0, 100.0,  568.0, '2026-01-15 21:10:00'),
  (5004, 4, 104, 'delivered',       'paid',     798.0, 40.0,   0.0,  838.0, '2026-01-20 18:45:00'),
  (5005, 5, 105, 'cancelled',       'refunded', 448.0, 40.0,   0.0,  488.0, '2026-01-25 12:00:00'),
  (5006, 1, 102, 'delivered',       'paid',     617.0, 40.0,  50.0,  607.0, '2026-02-01 19:00:00'),
  (5007, 2, 103, 'delivered',       'paid',     528.0, 40.0,   0.0,  568.0, '2026-02-05 20:30:00'),
  (5008, 3, 104, 'delivered',       'paid',     998.0, 40.0, 100.0,  938.0, '2026-02-10 21:00:00'),
  (5009, 4, 101, 'cancelled',       'refunded', 299.0, 40.0,   0.0,  339.0, '2026-02-14 13:15:00'),
  (5010, 5, 102, 'delivered',       'paid',     397.0, 40.0,   0.0,  437.0, '2026-02-18 19:45:00'),
  (5011, 6, 103, 'delivered',       'paid',     757.0, 40.0,  50.0,  747.0, '2026-02-22 20:00:00'),
  (5012, 7, 104, 'delivered',       'paid',    1097.0, 40.0,   0.0, 1137.0, '2026-03-01 18:30:00'),
  (5013, 8, 105, 'out_for_delivery','paid',     527.0, 40.0,   0.0,  567.0, '2026-03-05 20:10:00'),
  (5014, 1, 103, 'delivered',       'paid',     677.0, 40.0, 100.0,  617.0, '2026-03-10 19:20:00'),
  (5015, 2, 104, 'delivered',       'paid',     798.0, 40.0,   0.0,  838.0, '2026-03-15 21:00:00'),
  (5016, 3, 101, 'preparing',       'paid',     448.0, 40.0,  50.0,  438.0, '2026-03-20 19:55:00'),
  (5017, 4, 102, 'delivered',       'paid',     617.0, 40.0,   0.0,  657.0, '2026-04-01 20:00:00'),
  (5018, 5, 104, 'delivered',       'paid',    1098.0, 40.0, 100.0, 1038.0, '2026-04-10 18:00:00'),
  (5019, 7, 101, 'delivered',       'paid',     697.0, 40.0,   0.0,  737.0, '2026-04-20 19:30:00'),
  (5020, 8, 102, 'delivered',       'paid',     518.0, 40.0,  50.0,  508.0, '2026-05-01 20:10:00')
"""

ORDER_ITEMS = """
INSERT INTO order_items (order_item_id, order_id, menu_item_id, quantity, unit_price, item_total) VALUES
  (1,  5001, 2,  1, 299.0, 299.0),
  (2,  5001, 3,  1, 399.0, 399.0),
  (3,  5002, 7,  1, 299.0, 299.0),
  (4,  5002, 9,  1, 349.0, 349.0),
  (5,  5002, 10, 2,  49.0,  98.0),
  (6,  5003, 14, 1, 379.0, 379.0),
  (7,  5003, 15, 1, 229.0, 229.0),
  (8,  5004, 20, 1, 449.0, 449.0),
  (9,  5004, 21, 1, 349.0, 349.0),
  (10, 5005, 25, 1, 299.0, 299.0),
  (11, 5005, 27, 1, 149.0, 149.0),
  (12, 5006, 8,  1, 249.0, 249.0),
  (13, 5006, 9,  1, 349.0, 349.0),
  (14, 5006, 10, 2,  49.0,  98.0),
  (15, 5007, 16, 1, 299.0, 299.0),
  (16, 5007, 17, 1, 249.0, 249.0),
  (17, 5008, 20, 1, 449.0, 449.0),
  (18, 5008, 24, 1, 549.0, 549.0),
  (19, 5009, 2,  1, 299.0, 299.0),
  (20, 5010, 8,  1, 249.0, 249.0),
  (21, 5010, 7,  1, 299.0, 299.0),
  (22, 5011, 13, 1, 149.0, 149.0),
  (23, 5011, 14, 1, 379.0, 379.0),
  (24, 5011, 17, 1, 249.0, 249.0),
  (25, 5012, 20, 1, 449.0, 449.0),
  (26, 5012, 24, 1, 549.0, 549.0),
  (27, 5012, 22, 1, 149.0, 149.0),
  (28, 5013, 26, 1, 199.0, 199.0),
  (29, 5013, 29, 1, 349.0, 349.0),
  (30, 5014, 15, 1, 229.0, 229.0),
  (31, 5014, 16, 1, 299.0, 299.0),
  (32, 5014, 18, 1, 129.0, 129.0),
  (33, 5015, 20, 1, 449.0, 449.0),
  (34, 5015, 21, 1, 349.0, 349.0),
  (35, 5016, 2,  1, 299.0, 299.0),
  (36, 5016, 4,  1, 199.0, 199.0),
  (37, 5017, 9,  1, 349.0, 349.0),
  (38, 5017, 12, 1, 269.0, 269.0),
  (39, 5018, 20, 1, 449.0, 449.0),
  (40, 5018, 24, 1, 549.0, 549.0),
  (41, 5019, 2,  1, 299.0, 299.0),
  (42, 5019, 3,  1, 399.0, 399.0),
  (43, 5020, 8,  1, 249.0, 249.0),
  (44, 5020, 11, 2,  79.0, 158.0),
  (45, 5020, 10, 2,  49.0,  98.0)
"""

PAYMENTS = """
INSERT INTO payments (payment_id, order_id, payment_method, amount, payment_status) VALUES
  (1,  5001, 'UPI',    588.0,  'SUCCESS'),
  (2,  5002, 'CARD',   687.0,  'SUCCESS'),
  (3,  5003, 'UPI',    568.0,  'SUCCESS'),
  (4,  5004, 'WALLET', 838.0,  'SUCCESS'),
  (5,  5005, 'COD',    488.0,  'REFUNDED'),
  (6,  5006, 'UPI',    607.0,  'SUCCESS'),
  (7,  5007, 'CARD',   568.0,  'SUCCESS'),
  (8,  5008, 'UPI',    938.0,  'SUCCESS'),
  (9,  5009, 'CARD',   339.0,  'REFUNDED'),
  (10, 5010, 'COD',    437.0,  'SUCCESS'),
  (11, 5011, 'UPI',    747.0,  'SUCCESS'),
  (12, 5012, 'WALLET', 1137.0, 'SUCCESS'),
  (13, 5013, 'CARD',   567.0,  'SUCCESS'),
  (14, 5014, 'UPI',    617.0,  'SUCCESS'),
  (15, 5015, 'UPI',    838.0,  'SUCCESS'),
  (16, 5016, 'CARD',   438.0,  'SUCCESS'),
  (17, 5017, 'WALLET', 657.0,  'SUCCESS'),
  (18, 5018, 'UPI',    1038.0, 'SUCCESS'),
  (19, 5019, 'COD',    737.0,  'SUCCESS'),
  (20, 5020, 'CARD',   508.0,  'SUCCESS')
"""

# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

DROP_ORDER = [
    "DROP TABLE IF EXISTS payments",
    "DROP TABLE IF EXISTS order_items",
    "DROP TABLE IF EXISTS orders",
    "DROP TABLE IF EXISTS menu_items",
    "DROP TABLE IF EXISTS menu_categories",
    "DROP TABLE IF EXISTS restaurants",
    "DROP TABLE IF EXISTS users",
]

with engine.connect() as conn:
    # Enable FK enforcement for this connection
    conn.execute(text("PRAGMA foreign_keys = ON"))

    # Drop existing tables (reverse FK order to avoid constraint errors)
    print("Dropping existing tables...")
    for stmt in DROP_ORDER:
        conn.execute(text(stmt))

    # Create tables in FK-safe order
    print("Creating tables...")
    for stmt in DDL:
        conn.execute(text(stmt))

    # Insert seed data
    print("Seeding data...")
    for label, stmt in [
        ("users",           USERS),
        ("restaurants",     RESTAURANTS),
        ("menu_categories", MENU_CATEGORIES),
        ("menu_items",      MENU_ITEMS),
        ("orders",          ORDERS),
        ("order_items",     ORDER_ITEMS),
        ("payments",        PAYMENTS),
    ]:
        conn.execute(text(stmt))
        print(f"  [OK] {label}")

    conn.commit()

print("\n[DONE] Database setup complete.")
print("   Tables: users, restaurants, menu_categories, menu_items, orders, order_items, payments")
print("   Sample queries supported: JOINs, revenue analytics, ranking, date filtering, aggregations.")