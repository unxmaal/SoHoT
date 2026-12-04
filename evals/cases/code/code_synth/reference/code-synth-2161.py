# Imported by evals/importers from generated:evals.importers.code_synth v1 seed 603@9a8082722465612b071875da7b79985eb7025c9a.
def reduce_data(s):
    import re
    s = re.sub(r'\d+', lambda m: str(len(m.group())), s)
    s = s.swapcase()
    s = ' '.join(s.split()[:4])
    s = ' '.join(reversed(s.split()))
    s = ''.join(dict.fromkeys(s))
    s = ' '.join(w[::-1] for w in s.split())
    s = s.swapcase()
    import re
    s = re.sub(r'\d+', lambda m: str(len(m.group())), s)
    s = s.swapcase()
    import re
    s = re.sub(r'\d+', lambda m: str(len(m.group())), s)
    s = ''.join(dict.fromkeys(s))
    s = s[:9].ljust(9, '.')
    s = ' '.join(reversed(s.split()))
    s = s.replace('b', 'e')
    import itertools
    s = ''.join(str(len(list(g))) + k for k, g in itertools.groupby(s))
    s = s.replace('s', 'a')
    s = s.swapcase()
    s = s.lower()
    s = s[:8].ljust(8, '.')
    s = s.lower()
    s = ' '.join(w.capitalize() for w in s.split())
    s = ' '.join(s.split()[:3])
    s = ''.join(dict.fromkeys(s))
    s = s.upper()
    s = ' '.join(s.split())
    s = ''.join(chr((ord(c) - ord('a' if c.islower() else 'A') + 5) % 26 + ord('a' if c.islower() else 'A')) if c.isascii() and c.isalpha() else c for c in s)
    s = ''.join(sorted(s))
    s = ' '.join(w.capitalize() for w in s.split())
    s = ''.join(c for i, c in enumerate(s) if i == 0 or c != s[i - 1])
    s = s.replace('c', 'a')
    w = s.split()
    return max(w, key=len) if w else ''
