set +e
echo "===> df /root ==="; df -BG /root
echo; echo "===> /root top dirs ==="; du -x -BG -d1 /root 2>/dev/null | sort -nr | head -30
echo; echo "===> /root/perftest top dirs ==="; du -x -BG -d2 /root/perftest 2>/dev/null | sort -nr | head -40
echo; echo "===> all_v2 top dirs ==="; du -x -BG -d2 /root/perftest/all_v2 2>/dev/null | sort -nr | head -40
echo; echo "===> evalscope remnants ==="; du -x -BG -d3 /root/perftest 2>/dev/null | grep -E '/evalscope$|/evalscope/' | sort -nr | head -50
echo; echo "===> big logs >50M ==="; find /root/perftest -xdev \( -type f -size +50M -name '*.log' \) -o \( -type f -size +50M -name '*.out' \) 2>/dev/null | while read f; do du -h "$f"; done | sort -nr | head -30
echo; echo "===> files >500M under /root/perftest ==="; find /root/perftest -xdev -type f -size +500M 2>/dev/null | while read f; do du -h "$f"; done | sort -nr | head -50
echo; echo "===> results dirs summary ==="; for d in /root/perftest/all_v2/results* /root/perftest/sweep/results* /root/perftest/water_30_50_70_90/results* /root/perftest/*archive*; do [ -e "$d" ] && du -x -sh "$d"; done 2>/dev/null
echo; echo "===> old json/csv maybe junk counts ==="; find /root/perftest -xdev -type f \( -name '*.jsonl' -o -name '*.tmp' -o -name '*.bak' -o -name '*.old' -o -name '*.pyc' \) 2>/dev/null | wc -l
