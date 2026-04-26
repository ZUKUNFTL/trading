import sys; sys.path.insert(0,'.')
from analysis.fundamental_valuation import FundamentalValuator

v = FundamentalValuator('NVDA', proxy='http://127.0.0.1:7890', years_forward=1, discount_rate=0.10, margin_of_safety=0.20)

scenarios = [
    ('保守：增速50%, blend PE', 2.94, 0.50, 'blend'),
    ('乐观：增速100%, PEG法',   2.94, 1.00, 'peg'),
    ('前向EPS4.3，增速46%',     4.30, 0.46, 'blend'),
]
for name, eps, g, method in scenarios:
    r = v.compute_intrinsic_value(eps=eps, growth_rate=g, fair_pe_method=method)
    iv = r.get('intrinsic_value') or 0
    ms = r.get('margin_of_safety') or 0
    sig = r['signal']
    print(f'{name}: 内在价值={iv:.2f}, 安全边际={ms:.1%}, {sig}')
