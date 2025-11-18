from app import app, db, User
from werkzeug.security import generate_password_hash

username = "admin123"
password = "Admin@123"
full_name = "System Admin"

with app.app_context():
    existing = User.query.filter_by(user_id=username).first()
    if existing:
        print("Admin user already exists!")
    else:
        admin = User(
            user_id=username,
            name=full_name,
            role="admin"
        )
        admin.password_hash = generate_password_hash(password)

        db.session.add(admin)
        db.session.commit()

        print("Admin created successfully!")
        print("Login ID:", username)
        print("Password:", password)
