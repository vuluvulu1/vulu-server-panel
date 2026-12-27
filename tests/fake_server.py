"""Testlerde Java yerine çalışan sahte sunucu: konsoldan komut okur, "stop" gelince kaydedip kapanır."""
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
print("açılıyor ğüş")
if "--fail" in sys.argv:
    print("You need to agree to the EULA in order to run the server")
    sys.exit(0)
time.sleep(0.2)
print("[12:00:00] [Server thread/INFO]: Done (1.234s)! For help, type \"help\"")
for line in sys.stdin:
    c = line.strip()
    if c == "stop":
        print("Saving worlds")
        if "--slow-save" in sys.argv:                 # büyük dünya: uzun sürer ama yazmaya devam eder
            for i in range(6):
                time.sleep(0.5)
                print("Saving chunks for level", i)
        if "--hang" in sys.argv:                      # dünya kaydedildi, bir mod Java'yı açık bıraktı
            print("[12:00:00] [Server thread/INFO]: ThreadedAnvilChunkStorage: All dimensions are saved")
            time.sleep(60)
        sys.exit(0)
    if c == "op-stop":                                # oyundan /stop, ardından Java takılı kalır
        print("[12:00:00] [Server thread/INFO]: [jeb_: Stopping the server]")
        print("[12:00:00] [Server thread/INFO]: Stopping server")
        print("[12:00:00] [Server thread/INFO]: ThreadedAnvilChunkStorage: All dimensions are saved")
        time.sleep(60)
    if c == "crash-hang":                             # çöktü, kaydetti ama Java takılı kaldı
        print("[12:00:00] [Server thread/ERROR]: Encountered an unexpected exception")
        print("[12:00:00] [Server thread/INFO]: Stopping server")
        print("[12:00:00] [Server thread/INFO]: ThreadedAnvilChunkStorage: All dimensions are saved")
        time.sleep(60)
    if c == "crash":
        print("java.lang.RuntimeException: patladı")
        sys.exit(3)
    if c.startswith("flood"):
        for i in range(5000):
            print("satır", i)
    print("komut:", c)
