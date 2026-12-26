from .models import arxiv_id, normalized_title


def same_work(a, b):
    if a.identity and a.identity == b.identity:
        return True
    if a.arxiv and b.arxiv:
        return a.arxiv == b.arxiv
    if a.doi and b.doi and not (arxiv_id(a.doi) or arxiv_id(b.doi)):
        return False
    if normalized_title(a.title) != normalized_title(b.title) or abs(a.year - b.year) > 2:
        return False
    if a.authors and b.authors:
        return normalized_title(a.authors[0]).split()[-1:] == normalized_title(b.authors[0]).split()[-1:]
    return a.year == b.year


def group_records(records):
    """Do not bridge conflicting identifiers via a title-only record."""
    groups = []
    for record in records:
        for group in groups:
            if all(same_work(other, record) for other in group):
                if record not in group:
                    group.append(record)
                break
        else:
            groups.append([record])
    return groups
