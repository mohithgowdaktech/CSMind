from app.research import classify, quality_gate, search


def classifier(event, context):
    return {**event, "request_type": classify(event)}


def arxiv_fetcher(event, context):
    return {**event, "papers": search(event["topic"], event.get("broaden", False))}


def gate(event, context):
    return {**event, **quality_gate(event["papers"])}
