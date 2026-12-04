# Imported by evals/importers from generated:evals.importers.code_synth v1 seed 603@9a8082722465612b071875da7b79985eb7025c9a.
def apply_rules(s):
    s = s.lower()
    s = s.upper()
    s = ' '.join(reversed(s.split()))
    import re
    s = re.sub(r'\d+', lambda m: str(len(m.group())), s)
    s = s.lower()
    s = ''.join(c for c in s if not c.isdigit())
    s = ''.join(sorted(s))
    s = ' '.join(s.split()[:4])
    s = s.swapcase()
    s = ''.join(dict.fromkeys(s))
    s = ' '.join(s.split())
    s = ''.join(c for c in s if c.lower() not in 'aeiou')
    s = ' '.join(s.split()[:4])
    s = ''.join(c for c in s if c.lower() not in 'aeiou')
    s = s.lower()
    import re
    s = re.sub(r'\d+', lambda m: str(len(m.group())), s)
    s = ' '.join(w[::-1] for w in s.split())
    s = ''.join(c for c in s if c.lower() not in 'aeiou')
    s = s.lower()
    s = ' '.join(w.capitalize() for w in s.split())
    s = ''.join(sorted(s))
    s = ' '.join(reversed(s.split()))
    return min(set(s), key=lambda c: (-s.count(c), c)) if s else ''
