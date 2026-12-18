import os
import configparser
import urllib.parse
import base64
from datetime import datetime, timedelta
from apps import create_app, db
from apps.home.models import Site, Camera, WeeklyStatusSnapshot, HDDStatus, HDDStatusHistory, STSNotification, DeviceStatus
from apps.config import config_dict

def decode_key(encoded_str):
    if not encoded_str or encoded_str == '*** TERHAPUS OLEH SISTEM ***': return ""
    try:
        return base64.b64decode(encoded_str.encode('utf-8')).decode('utf-8')[::-1]
    except:
        return encoded_str

# Baca konfigurasi DB dari config.ini seperti run.py
base_path = os.path.abspath(os.path.dirname(__file__))
initial_config_file = os.path.join(base_path, "config.ini")
cp = configparser.ConfigParser(interpolation=None)
cp.read(initial_config_file)

config_mode = os.getenv('FLASK_CONFIGURATION', 'Production')
app_config = config_dict[config_mode.capitalize()]

if 'DATABASE' in cp:
    raw_db_pass = decode_key(cp['DATABASE']['db_pass']) 
    db_p = urllib.parse.quote_plus(raw_db_pass)         
    db_u = cp['DATABASE']['db_user']
    db_h = cp['DATABASE']['db_host']
    db_n = cp['DATABASE']['db_name']
    
    uri = f"postgresql://{db_u}:{db_p}@{db_h}:5432/{db_n}"
    app_config.SQLALCHEMY_DATABASE_URI = uri

app = create_app(app_config)

def seed_db():
    with app.app_context():
        # Backup users data
        from apps.authentication.models import Users
        existing_users = []
        try:
            existing_users = Users.query.all()
        except:
            pass
            
        # Bersihkan DB
        db.drop_all()
        db.create_all()

        # Restore users
        if existing_users:
            for u in existing_users:
                db.session.merge(u)
            db.session.commit()

        today = datetime.now()
        date_january = datetime(today.year, 1, 15) # 15 Januari (Pasti lewat dari limit 3 bulan / 90 hari)
        date_60_days_ago = today - timedelta(days=60)
        date_30_days_ago = today - timedelta(days=30)
        date_today = today

        dates = [date_january, date_60_days_ago, date_30_days_ago, date_today]

        # 1. SITE
        site_a = Site(name="Site A Alpha")
        db.session.add(site_a)
        db.session.commit()

        # 2. NVRs (Untuk test Drag & Drop Sorting)
        nvr1 = Camera(site_id=site_a.id, name="NVR Gedung 1", ip_address="192.168.1.100", device_type="NVR", channel=0, sort_order=0)
        nvr2 = Camera(site_id=site_a.id, name="NVR Gedung 2", ip_address="192.168.1.101", device_type="NVR", channel=0, sort_order=1)
        nvr3 = Camera(site_id=site_a.id, name="NVR Parkiran", ip_address="192.168.1.102", device_type="NVR", channel=0, sort_order=2)
        
        db.session.add_all([nvr1, nvr2, nvr3])
        db.session.commit()

        # 3. CAMERAS (Channels)
        cam1 = Camera(site_id=site_a.id, name="Cam Lobby", ip_address="192.168.1.100", device_type="Channel", channel=1, sort_order=0)
        cam2 = Camera(site_id=site_a.id, name="Cam Koridor", ip_address="192.168.1.100", device_type="Channel", channel=2, sort_order=1)
        
        # CTP Error Camera (Ditentukan dari STSNotification, bukan kolom Camera)
        cam3 = Camera(site_id=site_a.id, name="Cam Gudang (CTP)", ip_address="192.168.1.101", device_type="Channel", channel=1)
        cam4 = Camera(site_id=site_a.id, name="Cam Pintu Masuk", ip_address="192.168.1.102", device_type="Channel", channel=1)

        db.session.add_all([cam1, cam2, cam3, cam4])
        db.session.commit()

        # 4. WEEKLY SNAPSHOTS (Untuk Export & Filter 3 Bulan)
        for cam in [cam1, cam2, cam3, cam4]:
            for d in dates:
                snap = WeeklyStatusSnapshot(
                    camera_id=cam.id,
                    status="Online" if d != date_today else "No Video",
                    snapshot_date=d
                )
                db.session.add(snap)
        
        # 5. HDD STATUS & HISTORY
        for nvr in [nvr1, nvr2, nvr3]:
            # Current Status
            hdd = HDDStatus(camera_id=nvr.id, disk_no=1, capacity="4.00 TB", status="Normal", serial_number=f"SN-{nvr.id}-001")
            db.session.add(hdd)
            
            # History
            for d in dates:
                hist = HDDStatusHistory(
                    camera_id=nvr.id, disk_no=1, snapshot_date=d,
                    status="Normal", capacity_at_time="4.00 TB", free_space_at_time="1.50 TB"
                )
                db.session.add(hist)
        
        # 6. STS NOTIFICATIONS (Untuk test format nama NVR di Logs)
        sts1 = STSNotification(camera_id=cam1.id, issue_type="Camera Offline", is_logged=False, created_at=today - timedelta(hours=2))
        sts2 = STSNotification(camera_id=nvr2.id, issue_type="NVR Offline", is_logged=False, created_at=today - timedelta(hours=1))
        sts3 = STSNotification(camera_id=nvr1.id, issue_type="HDD Error", is_logged=False, created_at=today)
        db.session.add_all([sts1, sts2, sts3])

        # 7. LATEST DEVICE STATUS (Untuk halaman utama)
        for d in [nvr1, nvr2, nvr3, cam1, cam2, cam3, cam4]:
            ds = DeviceStatus(camera_id=d.id, status="Online", checked_at=today)
            db.session.add(ds)

        db.session.commit()
        print("✅ Database Seeded Successfully with Test Data!")

if __name__ == '__main__':
    seed_db()
