-- Synthetic data for a fictional company, Lantern Hall Events. Season 2026, Q3 = Jul 1 to Sep 30.
CREATE TABLE sponsors (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  tier TEXT NOT NULL CHECK (tier IN ('Platinum', 'Gold', 'Silver')),
  industry TEXT NOT NULL,
  account_manager TEXT NOT NULL,
  is_test INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE deals (
  id INTEGER PRIMARY KEY,
  sponsor_id INTEGER NOT NULL REFERENCES sponsors(id),
  season TEXT NOT NULL,
  start_date TEXT NOT NULL,
  end_date TEXT NOT NULL,
  contract_value INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('active', 'renewal_pending', 'churned'))
);

CREATE TABLE events (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  venue TEXT NOT NULL,
  event_date TEXT NOT NULL,
  category TEXT NOT NULL,
  capacity INTEGER NOT NULL
);

CREATE TABLE attendance (
  event_id INTEGER PRIMARY KEY REFERENCES events(id),
  tickets_sold INTEGER NOT NULL,
  scanned INTEGER NOT NULL
);

CREATE TABLE activations (
  id INTEGER PRIMARY KEY,
  sponsor_id INTEGER NOT NULL REFERENCES sponsors(id),
  event_id INTEGER NOT NULL REFERENCES events(id),
  activation_type TEXT NOT NULL,
  delivered INTEGER NOT NULL CHECK (delivered IN (0, 1))
);

CREATE TABLE invoices (
  id INTEGER PRIMARY KEY,
  sponsor_id INTEGER NOT NULL REFERENCES sponsors(id),
  amount INTEGER NOT NULL,
  issued_date TEXT NOT NULL,
  due_date TEXT NOT NULL,
  paid_date TEXT
);

INSERT INTO sponsors VALUES
  (1, 'Brightline Bank', 'Platinum', 'Financial services', 'M. Alvarez', 0),
  (2, 'Corvid Telecom', 'Platinum', 'Telecommunications', 'R. Osei', 0),
  (3, 'Harrow Motors', 'Gold', 'Automotive', 'M. Alvarez', 0),
  (4, 'Pellucid Water', 'Gold', 'Beverage', 'J. Tran', 0),
  (5, 'Quillfeather Books', 'Silver', 'Retail', 'J. Tran', 0),
  (6, 'Saltmarsh Health', 'Gold', 'Healthcare', 'R. Osei', 0),
  (7, 'Tinder & Thyme', 'Silver', 'Restaurants', 'J. Tran', 0),
  (8, 'Umbra Solar', 'Silver', 'Energy', 'M. Alvarez', 0),
  (9, 'TEST Sponsor A', 'Silver', 'Test', 'system', 1),
  (10, 'TEST Sponsor B', 'Silver', 'Test', 'system', 1);

INSERT INTO deals VALUES
  (101, 1, '2026', '2026-01-01', '2026-12-31', 420000, 'renewal_pending'),
  (102, 2, '2026', '2026-01-01', '2026-12-31', 385000, 'active'),
  (103, 3, '2026', '2026-03-01', '2026-12-31', 180000, 'active'),
  (104, 4, '2026', '2026-01-01', '2026-12-31', 150000, 'renewal_pending'),
  (105, 5, '2026', '2026-04-01', '2026-12-31', 45000, 'active'),
  (106, 6, '2026', '2026-01-01', '2026-12-31', 165000, 'active'),
  (107, 7, '2026', '2026-05-01', '2026-12-31', 38000, 'churned'),
  (108, 8, '2026', '2026-06-01', '2026-12-31', 52000, 'active');

INSERT INTO events VALUES
  (201, 'Summer Lights Festival', 'Riverfront Lawn', '2026-07-04', 'concert', 12000),
  (202, 'Lantern Hall Classic 5K', 'Harbor Park', '2026-07-18', 'sports', 3000),
  (203, 'Founders Tech Summit', 'Main Hall', '2026-07-29', 'conference', 2500),
  (204, 'Jazz on the Pier', 'Pier 9 Stage', '2026-08-08', 'concert', 4000),
  (205, 'Neighborhood Market Days', 'Harbor Park', '2026-08-15', 'community', 6000),
  (206, 'Late Summer Rock Night', 'Riverfront Lawn', '2026-08-29', 'concert', 12000),
  (207, 'Regional Esports Cup', 'Main Hall', '2026-09-12', 'sports', 2500),
  (208, 'Harvest Food Fair', 'Harbor Park', '2026-09-26', 'community', 6000);

INSERT INTO attendance VALUES
  (201, 11400, 10950),
  (202, 2100, 1980),
  (203, 2350, 2210),
  (204, 2480, 2300),
  (205, 5100, 4800),
  (206, 7900, 7400),
  (207, 1520, 1410),
  (208, 5600, 5320);

INSERT INTO activations VALUES
  (301, 1, 201, 'Main stage naming', 1),
  (302, 1, 206, 'VIP lounge', 1),
  (303, 1, 203, 'Keynote sponsorship', 0),
  (304, 2, 201, 'Wi-Fi network naming', 1),
  (305, 2, 207, 'Broadcast overlay', 1),
  (306, 3, 202, 'Finish line display', 1),
  (307, 3, 205, 'Test drive area', 0),
  (308, 4, 202, 'Hydration stations', 1),
  (309, 4, 208, 'Sampling booth', 1),
  (310, 5, 205, 'Reading tent', 1),
  (311, 6, 202, 'First aid tent', 1),
  (312, 6, 204, 'Wellness lounge', 0),
  (313, 7, 208, 'Chef demo stage', 1),
  (314, 8, 205, 'Solar charging stations', 1);

INSERT INTO invoices VALUES
  (401, 1, 105000, '2026-07-01', '2026-07-31', '2026-07-28'),
  (402, 2, 96250, '2026-07-01', '2026-07-31', NULL),
  (403, 3, 45000, '2026-07-01', '2026-07-31', '2026-08-04'),
  (404, 4, 37500, '2026-07-01', '2026-07-31', NULL),
  (405, 5, 11250, '2026-08-01', '2026-08-31', '2026-08-30'),
  (406, 6, 41250, '2026-08-01', '2026-08-31', NULL),
  (407, 7, 9500, '2026-08-01', '2026-08-31', NULL),
  (408, 8, 13000, '2026-09-01', '2026-09-30', '2026-09-29'),
  (409, 1, 105000, '2026-10-01', '2026-10-31', NULL),
  (410, 3, 45000, '2026-09-01', '2026-09-30', NULL);
