"""Bounded tariff recovery through the existing Octopus integration's client.

No API key is read or copied. The adapter targets the configured import meter,
uses its dated agreements and only calls the client's read-only rates method.
"""
import asyncio
from datetime import datetime,timedelta,timezone
import math

UTC=timezone.utc
HALF=timedelta(minutes=30)
WINDOW=timedelta(days=7)
MAX_WINDOWS=4


class RateRecoveryError(Exception):
    """A redacted recovery error; never include upstream account details."""


def aware(value):
    stamp=value if isinstance(value,datetime) else datetime.fromisoformat(str(value).replace('Z','+00:00'))
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError
    return stamp.astimezone(UTC)


def missing_slots(energy,rates):
    result=set()
    for key,value in energy.items():
        if value:
            start=aware(key.split('|')[1])
            for slot in (start,start+HALF):
                if slot.isoformat() not in rates:result.add(slot)
    return result


def select_meter(hass,entity):
    """Normalized account schema verified against Octopus Energy 19.3.0."""
    state=hass.states.get(entity) if entity else None
    if state is None or state.attributes.get('is_export') is True:
        raise RateRecoveryError('Select an available Octopus import rates event')
    point=state.attributes.get('mpan');serial=state.attributes.get('serial_number')
    if not point or not serial:raise RateRecoveryError('The selected rates event has no import meter binding')
    matches=[]
    try:
        for runtime in hass.data.get('octopus_energy',{}).values():
            if not isinstance(runtime,dict):continue
            result=runtime.get('ACCOUNT');account=getattr(result,'account',None)
            client=runtime.get('CLIENT')
            if not account or not callable(getattr(client,'async_get_electricity_rates',None)):continue
            for item in account['electricity_meter_points']:
                if item['mpan']!=point:continue
                for meter in item['meters']:
                    if meter['serial_number']==serial and meter.get('is_export') is False:
                        matches.append((client,meter,item['agreements']))
        if len(matches)!=1:raise ValueError
        return matches[0]
    except (KeyError,TypeError,AttributeError,ValueError):
        raise RateRecoveryError('Unable to uniquely match the configured Octopus import meter') from None


def agreement_windows(agreements,needed):
    """Reject conflicting agreements; never extend today's tariff backwards."""
    intervals=[]
    for item in agreements:
        start=aware(item['start']);end=aware(item['end']) if item.get('end') else datetime.max.replace(tzinfo=UTC)
        if start>=end or not item.get('product_code') or not item.get('tariff_code'):raise ValueError
        intervals.append((start,end,item['product_code'],item['tariff_code']))
    intervals=sorted(set(intervals))
    for a,b in zip(intervals,intervals[1:]):
        if a[1]>b[0]:raise ValueError
    result=[]
    for start,end,product,tariff in intervals:
        relevant=sorted(t for t in needed if start<=t and t+HALF<=end)
        while relevant:
            a=relevant[0];b=min(a+WINDOW,end,max(relevant)+HALF)
            result.append((product,tariff,a,b))
            relevant=[t for t in relevant if t>=b]
    return result


def normalize_rates(rows,start,end):
    """Client REST rate values are pence; event attributes are already GBP."""
    if not isinstance(rows,list):raise ValueError
    result={}
    for row in rows:
        a,b=aware(row['start']),aware(row['end'])
        if a<start or b>end:continue
        if a.minute not in (0,30) or a.second or a.microsecond or b-a!=HALF:raise ValueError
        if row.get('is_capped') or row.get('is_intelligent_adjusted'):continue
        value=row['value_inc_vat']
        if isinstance(value,bool):raise ValueError
        price=float(value)/100
        if not math.isfinite(price):raise ValueError
        key=a.isoformat()
        if key in result and result[key]!=price:raise ValueError
        result[key]=price
    return result


class RateRecovery:
    def __init__(self,hass,entity,*,sleep=asyncio.sleep):
        self.hass=hass;self.entity=entity;self.sleep=sleep
        self.pending=False;self.retry_after=0;self.stopped=False

    def due(self,now):
        return not self.stopped and self.pending and now.timestamp()>=self.retry_after

    async def async_recover(self,energy,effective,state,now):
        needed=missing_slots(energy,effective)
        self.pending=bool(needed)
        self.retry_after=state.get('retry_after',0)
        if not needed:return {},{'status':'complete','recovered_slots':0,'missing_rate_slots':0}
        if now.timestamp()<self.retry_after:
            return {},{'status':'retry_later','recovered_slots':0,'missing_rate_slots':len(needed)}
        fetched={}
        try:
            client,meter,agreements=select_meter(self.hass,self.entity)
            jobs=agreement_windows(agreements,needed)
            for product,tariff,start,end in jobs[:MAX_WINDOWS]:
                if self.stopped:raise asyncio.CancelledError
                await self.sleep(1)
                if self.stopped:raise asyncio.CancelledError
                async with asyncio.timeout(45):
                    rows=await client.async_get_electricity_rates(product,tariff,bool(meter.get('is_smart_meter')),start,end)
                normalized=normalize_rates(rows,start,end)
                for key,value in normalized.items():
                    if key not in effective and key not in fetched:fetched[key]=value
            remaining=needed-{aware(key) for key in fetched}
            self.pending=bool(remaining)
            # Missing agreements/rates are reported and retried slowly, not guessed.
            self.retry_after=now.timestamp()+3600 if remaining and not fetched else 0
            state.update(retry_after=self.retry_after,last_attempt=now.isoformat())
            return fetched,{'status':'pending' if remaining else 'complete','recovered_slots':len(fetched),'missing_rate_slots':len(remaining)}
        except asyncio.CancelledError:raise
        except Exception:
            self.pending=True;self.retry_after=now.timestamp()+3600
            state.update(retry_after=self.retry_after,last_attempt=now.isoformat())
            # Earlier successful windows can be persisted even if a later one failed.
            return fetched,{'status':'deferred','recovered_slots':len(fetched),'missing_rate_slots':len(needed-{aware(key) for key in fetched})}
