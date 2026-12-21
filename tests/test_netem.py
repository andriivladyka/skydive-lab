import unittest

from skydive_lab.netem import NetemClient, NetemError


class NetemClientTests(unittest.TestCase):
    def test_missing_address_explains_what_to_set(self):
        with self.assertRaisesRegex(NetemError, "netem_url"):
            NetemClient("", "token").status()


if __name__ == "__main__":
    unittest.main()
