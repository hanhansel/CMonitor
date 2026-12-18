# apps/home/device_api.py
# =========================================================
# PATH API NVR PER MERK (satu-satunya tempat)
# ---------------------------------------------------------
# Dipakai oleh ai_report.py (status kamera & snapshot) dan
# hdd_checker.py (status HDD). Semua request memakai Digest auth.
#   {channel} = nomor channel kamera
#   {stream}  = ID stream Hikvision (channel + "01", mis. channel 7 -> "701")
# =========================================================

# Uniview (UNV)
UNV_CHANNELS = "/LAPI/V1.0/Channels/System/ChannelDetailInfos"
UNV_SNAPSHOT_PREVIEW = "/LAPI/V1.0/Channels/{channel}/Media/Video/Streams/0/PreviewSnapshot"
UNV_SNAPSHOT = "/LAPI/V1.0/Channels/{channel}/Media/Video/Streams/0/Snapshot"
UNV_STORAGE = "/LAPI/V1.0/Storage/Containers/DetailInfos"

# Hikvision
HIK_CHANNELS = "/ISAPI/System/Video/inputs/channels"
HIK_SNAPSHOT = "/ISAPI/Streaming/channels/{stream}/picture"
HIK_STORAGE = "/ISAPI/ContentMgmt/Storage/hdd"


def device_url(ip, path, **params):
    """URL lengkap: http://<ip><path>, dengan {channel} / {stream} diisi dari params."""
    return f"http://{ip}{path.format(**params)}"
