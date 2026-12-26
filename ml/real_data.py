"""Adapters for documented real horticultural sales and the M5 quantity benchmark."""
import argparse,hashlib
from pathlib import Path
import pandas as pd
import numpy as np

def sha256(path):
    h=hashlib.sha256()
    with open(path,"rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""):h.update(chunk)
    return h.hexdigest()

def horticulture_cashier(path):
    d=pd.read_csv(path,sep=";",decimal=",")
    date=pd.to_datetime(d.Date,format="%Y-%m-%d")
    # Both series are daily turnover, not stems; keep units explicit.
    cols={"CutFlowers":d.CutFlowers,"PottedPlants":d.PotOwn+d.PotPurchased}
    return pd.concat([pd.DataFrame({"date":date,"item":name,"store":"German_horticulture",
              "qty":values,"temp":d.mean_temp,"holiday":d.public_holiday.ne("no").astype(int),
              "school_holiday":d.school_holiday.ne("no").astype(int)}) for name,values in cols.items()],ignore_index=True)

def horticulture_tulips(path):
    d=pd.read_csv(path,sep=";",decimal=",")
    return pd.DataFrame({"date":pd.to_datetime(d.Date,format="%d.%m.%Y"),"item":"Tulips",
                         "store":"German_horticulture","qty":d.SoldTulips,"temp":d.mean_temp,
                         "holiday":d.public_holiday.ne("no").astype(int),"school_holiday":d.school_holiday.ne("no").astype(int)})
def m5_quantity(path):
    import pyarrow.parquet as pq
    # Fixed series IDs, not selected on test accuracy. M5 SKUs are anonymised food items, not flowers.
    names=[f"FOODS_1_{i:03d}" for i in range(1,11)]
    stores=["CA_1","TX_1"]
    f=pq.ParquetFile(path)
    cols=f.schema.names
    # The published derived table has one row per item/store/day.
    idcol="item_id" if "item_id" in cols else "item"
    storecol="store_id" if "store_id" in cols else "store"
    datecol=next(c for c in ("date","ds","datetime") if c in cols)
    qtycol=next(c for c in ("sales","y","qty","units_sold","demand") if c in cols)
    events=[c for c in ("event_name_1","event_name_2","event_type_1","event_type_2") if c in cols]
    d=pd.read_parquet(path,columns=[idcol,storecol,datecol,qtycol]+events,
                      filters=[(idcol,"in",names),(storecol,"in",stores)])
    holiday=np.zeros(len(d),dtype=int)
    for c in events:
        holiday|=(d[c].notna() & ~d[c].astype(str).isin(["","None","nan","<NA>","None"])).to_numpy().astype(int)
    return pd.DataFrame({"date":pd.to_datetime(d[datecol]),"item":d[idcol].astype(str),"store":d[storecol].astype(str),
                         "qty":d[qtycol],"temp":np.nan,"holiday":holiday,"school_holiday":0})
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--source",choices=["cashier","tulips","m5"],required=True)
    ap.add_argument("--input",type=Path,required=True);ap.add_argument("--output",type=Path,required=True)
    a=ap.parse_args();d={"cashier":horticulture_cashier,"tulips":horticulture_tulips,"m5":m5_quantity}[a.source](a.input)
    d.to_csv(a.output,index=False)
    print("Source SHA256",sha256(a.input),"rows",len(d),"observed",d.qty.notna().sum(),
          "series",d.groupby(["item","store"]).ngroups,"first",d.date.min(),"last",d.date.max())
if __name__=="__main__":main()
