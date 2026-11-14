import csv
import time
from dvfisk import DVFiskClient


with DVFiskClient() as client:
    counties = client.get_sers_aggregated_lan()

print(f"Received {len(counties)} lan records")
#county = counties[0]
counter = 0
for county in counties:
    counter += 1
    data = client.get_sers_aggregated_report(county = county)
    if data:
        if counter == 1:
            fieldnames = list(data[0].keys())
            file = open(
                "report.csv",
                "w",
                newline="",
                encoding="utf-8-sig",
            )
            writer = csv.DictWriter(
                file,
                fieldnames=fieldnames,
            )
            writer.writeheader()
        writer.writerows(data)
        print(f"Wrote lan {county} records")
    time.sleep(1)
file.close()
