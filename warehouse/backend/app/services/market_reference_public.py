"""Explicit allowlist for the ordinary market-reference response."""


# An offer, recognised by its price, loses everything that names the market source.
OFFER_SOURCE=("source","article","url","evidence_id","source_sha","observation_id","oem","condition_raw")


def without_sources(value):
    """Copy of a guidance or pricing report a client may see: prices and dates stay, the listing does not."""
    if isinstance(value,list):
        return [without_sources(v) for v in value]
    if not isinstance(value,dict):
        return value
    hidden=OFFER_SOURCE if "amount" in value and "observed_at" in value else ()
    return {k:without_sources(v) for k,v in value.items() if k not in hidden}


def public_example(e, *, links=False):
    row={k:e[k] for k in ("amount","currency","observed_at") if k in e}
    if links and e.get("url"):
        from app.services.aleto_adapter import source_url
        from urllib.parse import urlsplit
        try:
            candidate=e["url"]
            from app.services import autopalma_market_reference as autopalma
            url=autopalma.validated_url(candidate) if urlsplit(candidate).hostname==autopalma.HOST else source_url(candidate)
            p=urlsplit(url)
            if p.path not in ("", "/") and not p.query:
                row["reference_url"]=url
        except (ValueError,TypeError):
            pass
    return row


def public_groups(groups, *, links=False):
    result=[]
    for g in groups:
        row={k:g[k] for k in ("currency","condition","match","offer_count","minimum","maximum","average","observed_at","availability","assembly") if k in g}
        if links and (g.get("match_basis"),g.get("source_name")) in (("brand_oem","AutoPalma"),("name_model","Aleto")):
            row.update(match_basis=g["match_basis"],source_name=g["source_name"])
        row["examples"]=[public_example(e,links=links) for e in g.get("examples",[])]
        result.append(row)
    return result


def public_reference(raw):
    guidance=raw.get("guidance",{})
    return dict(status=raw.get("status"),checked_at=raw.get("checked_at"),
        observed_at=raw.get("observed_at"),fresh_data_fetched=bool(raw.get("fresh_data_fetched")),
        truncated=bool(guidance.get("truncated")),references=public_groups(guidance.get("aleto_reference",[])),
        historical=[public_example(e) for e in raw.get("offers",[]) if e.get("status")=="historical_not_recommendation"])
