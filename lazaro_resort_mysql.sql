-- Lazaro Private Resort - MySQL/MariaDB database (for XAMPP / phpMyAdmin)
-- Generated from lazaro_resort.db (SQLite). Import via phpMyAdmin > Import.
CREATE DATABASE IF NOT EXISTS lazaro_resort CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE lazaro_resort;
SET FOREIGN_KEY_CHECKS=0;

CREATE TABLE IF NOT EXISTS users (
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(150) NOT NULL,
  email VARCHAR(190) NOT NULL UNIQUE,
  password_hash VARCHAR(255) NOT NULL,
  role ENUM('Owner','Staff') NOT NULL,
  active TINYINT NOT NULL DEFAULT 1,
  can_bookings TINYINT DEFAULT 1,
  can_payments TINYINT DEFAULT 0,
  can_maintenance TINYINT DEFAULT 1,
  can_guests TINYINT DEFAULT 1,
  created_at VARCHAR(30) NOT NULL,
  phone VARCHAR(50) DEFAULT '',
  last_login VARCHAR(30) DEFAULT ''
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS resort (
  id INT PRIMARY KEY,
  name VARCHAR(200) NOT NULL,
  description TEXT, phone VARCHAR(50) DEFAULT '', email VARCHAR(190) DEFAULT '',
  address TEXT, facebook VARCHAR(255) DEFAULT '', hours VARCHAR(255) DEFAULT '',
  policies TEXT, cover_image VARCHAR(255) DEFAULT '', logo VARCHAR(255) DEFAULT '',
  payment_instructions TEXT, bank_name VARCHAR(100) DEFAULT '',
  bank_account_number VARCHAR(80) DEFAULT '', gcash_number VARCHAR(40) DEFAULT '',
  payment_qr VARCHAR(255) DEFAULT '',
  CHECK (id=1)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS accommodations (
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(150) NOT NULL,
  kind VARCHAR(50) NOT NULL,
  description TEXT,
  price DECIMAL(10,2) NOT NULL DEFAULT 0,
  price_unit VARCHAR(40) NOT NULL DEFAULT 'per booking',
  capacity INT NOT NULL DEFAULT 1,
  amenities TEXT,
  image VARCHAR(255) DEFAULT '',
  active TINYINT NOT NULL DEFAULT 1,
  status VARCHAR(30) NOT NULL DEFAULT 'Available',
  created_at VARCHAR(30) NOT NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS accommodation_photos (
  id INT AUTO_INCREMENT PRIMARY KEY,
  accommodation_id INT NOT NULL,
  filename VARCHAR(255) NOT NULL,
  created_at VARCHAR(30) NOT NULL,
  KEY idx_acc_photos (accommodation_id),
  FOREIGN KEY (accommodation_id) REFERENCES accommodations(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS guests (
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(150) NOT NULL,
  email VARCHAR(190) NOT NULL,
  phone VARCHAR(50) NOT NULL,
  facebook VARCHAR(255) DEFAULT '',
  created_at VARCHAR(30) NOT NULL,
  UNIQUE KEY uq_guest (email, phone)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS reservations (
  id INT AUTO_INCREMENT PRIMARY KEY,
  reference VARCHAR(40) NOT NULL UNIQUE,
  guest_id INT NOT NULL,
  accommodation_id INT NOT NULL,
  checkin VARCHAR(30) NOT NULL,
  checkout VARCHAR(30) DEFAULT '',
  booking_type VARCHAR(30) DEFAULT 'Overnight',
  guests_count INT NOT NULL,
  amount DECIMAL(10,2) NOT NULL DEFAULT 0,
  down_payment DECIMAL(10,2) NOT NULL DEFAULT 0,
  status VARCHAR(30) NOT NULL DEFAULT 'Pending',
  payment_status VARCHAR(30) NOT NULL DEFAULT 'Unpaid',
  message TEXT, decline_reason TEXT, internal_note TEXT,
  created_at VARCHAR(30) NOT NULL,
  updated_at VARCHAR(30) NOT NULL,
  KEY idx_res_dates (checkin, checkout, status),
  KEY idx_res_status (status),
  KEY idx_res_created (created_at),
  FOREIGN KEY (guest_id) REFERENCES guests(id),
  FOREIGN KEY (accommodation_id) REFERENCES accommodations(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS payments (
  id INT AUTO_INCREMENT PRIMARY KEY,
  reservation_id INT NOT NULL,
  amount DECIMAL(10,2) NOT NULL,
  method VARCHAR(50) NOT NULL,
  reference_note VARCHAR(255) DEFAULT '',
  payment_date VARCHAR(30) NOT NULL,
  status VARCHAR(30) NOT NULL DEFAULT 'Verified',
  verified_by INT NULL,
  created_at VARCHAR(30) NOT NULL,
  KEY idx_pay_res (reservation_id, status),
  FOREIGN KEY (reservation_id) REFERENCES reservations(id),
  FOREIGN KEY (verified_by) REFERENCES users(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS maintenance (
  id INT AUTO_INCREMENT PRIMARY KEY,
  reference VARCHAR(40) NOT NULL UNIQUE,
  accommodation_id INT NULL,
  facility VARCHAR(150) NOT NULL,
  category VARCHAR(80) NOT NULL,
  description TEXT NOT NULL,
  priority VARCHAR(30) NOT NULL DEFAULT 'Normal',
  status VARCHAR(30) NOT NULL DEFAULT 'Pending',
  reporter_id INT NULL,
  assigned_to INT NULL,
  resolution TEXT,
  reported_at VARCHAR(30) NOT NULL,
  resolved_at VARCHAR(30) DEFAULT '',
  updated_by INT NULL,
  updated_at VARCHAR(30) DEFAULT '',
  blocks_accommodation TINYINT NOT NULL DEFAULT 0,
  KEY idx_maint_status (status),
  FOREIGN KEY (accommodation_id) REFERENCES accommodations(id),
  FOREIGN KEY (reporter_id) REFERENCES users(id),
  FOREIGN KEY (assigned_to) REFERENCES users(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS notifications (
  id INT AUTO_INCREMENT PRIMARY KEY,
  recipient_id INT NULL,
  category VARCHAR(50) NOT NULL,
  title VARCHAR(200) NOT NULL,
  message TEXT NOT NULL,
  related_type VARCHAR(50) DEFAULT '',
  related_id INT DEFAULT 0,
  is_read TINYINT NOT NULL DEFAULT 0,
  created_at VARCHAR(30) NOT NULL,
  KEY idx_notif_user (recipient_id, is_read),
  FOREIGN KEY (recipient_id) REFERENCES users(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS favorites (
  id INT AUTO_INCREMENT PRIMARY KEY,
  user_id INT NOT NULL,
  target_type VARCHAR(50) NOT NULL,
  target_id INT NOT NULL,
  created_at VARCHAR(30) NOT NULL,
  UNIQUE KEY uq_fav (user_id, target_type, target_id),
  FOREIGN KEY (user_id) REFERENCES users(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS activity_logs (
  id INT AUTO_INCREMENT PRIMARY KEY,
  user_id INT NULL,
  action VARCHAR(150) NOT NULL,
  related_type VARCHAR(50) DEFAULT '',
  related_id INT DEFAULT 0,
  details TEXT,
  created_at VARCHAR(30) NOT NULL,
  FOREIGN KEY (user_id) REFERENCES users(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS resort_photos (
  id INT AUTO_INCREMENT PRIMARY KEY,
  filename VARCHAR(255) NOT NULL,
  caption VARCHAR(255) DEFAULT '',
  category VARCHAR(80) NOT NULL DEFAULT 'Resort Photos',
  uploaded_by INT NULL,
  created_at VARCHAR(30) NOT NULL,
  FOREIGN KEY (uploaded_by) REFERENCES users(id)
) ENGINE=InnoDB;


-- Data
INSERT INTO users (`id`,`name`,`email`,`password_hash`,`role`,`active`,`can_bookings`,`can_payments`,`can_maintenance`,`can_guests`,`created_at`,`phone`,`last_login`) VALUES (1, 'Resort Owner', 'owner@lazaro.local', 'pbkdf2:sha256:600000$3841cfbc1540f91a$a3L7JD8lokKu2uAXY7RQCAERnb5sD3nezcdmX2OH4Qs=', 'Owner', 1, 1, 1, 1, 1, '2026-10-15 00:00:00', '', '');
INSERT INTO resort (`id`,`name`,`description`,`phone`,`email`,`address`,`facebook`,`hours`,`policies`,`cover_image`,`logo`,`payment_instructions`) VALUES (1, 'Lazaro Private Resort', 'Update with verified resort details.', '', '', '', '', '', '', '', '', '');
INSERT INTO accommodations (`id`,`name`,`kind`,`description`,`price`,`price_unit`,`capacity`,`amenities`,`image`,`active`,`status`,`created_at`) VALUES (1, 'Demo Family Cottage', 'Cottage', 'DEMO RECORD — replace with actual resort details and rate.', 0.0, 'per booking', 8, 'Owner to configure', '', 1, 'Available', '2026-10-15 00:00:00');

SET FOREIGN_KEY_CHECKS=1;