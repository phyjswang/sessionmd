import unittest

from sessionmd.math import normalize_math as norm


class Math(unittest.TestCase):
    def conversion(self, before, after):
        self.assertEqual(norm(before), after)
        self.assertEqual(norm(after), after)

    def test_scientific_prose_and_macros(self):
        aligned = '\n'.join([r'\begin{aligned}', r'H &= H_0 + V \\', r'E &= \frac{a}{b}', r'\end{aligned}'])
        self.conversion('Inline: \\(E=mc^2\\).\n\\[\n' + aligned + '\n\\]',
                        'Inline: $E=mc^2$.\n$$\n' + aligned + '\n$$')

    def test_currency_escapes_shell_and_code_spans(self):
        s = r'It costs $100 or $200. Use `$HOME` and `` `\(x\)` ``; \$7, \\(x\\), $x^2$, $$\sum_i x_i$$.'
        self.conversion(s + r' Now \(x\), \(y\).', s + ' Now $x$, $y$.')

    def test_existing_math_and_ambiguous_delimiters(self):
        for s in (r'$a+\(b\)$', '$$\n\\(x\\)\n$$', r'\(not closed', r'\]no opener', r'\(x\]', r'\\[no\\]'):
            with self.subTest(s=s):
                self.conversion(s, s)

    def test_variable_fences_block_quotes_and_indented_examples(self):
        for fence in ['````', '~~~~']:
            s = f'{fence}python\n```\n' + r'print(r"\(x\)")' + '\n```\n' + fence
            self.conversion(s + '\n\\(y\\)', s + '\n$y$')
        s = '> ```\n> \\(q\\)\n> ```\n\n    echo \\(a\\)\n\t\\[b\\]\n'
        self.conversion(s, s)
        listed = '- ```sh\n  echo \\(literal\\)\n  ```\n'
        self.conversion(listed + r'\(x\)', listed + '$x$')

    def test_multiline_inline_code(self):
        s = '`literal\n\\(x\\)`'
        self.conversion(s + r' then \(y\)', s + ' then $y$')
