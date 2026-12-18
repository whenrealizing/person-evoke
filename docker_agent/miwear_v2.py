from evoke.miwear import *  # noqa: F401, F403
from evoke.miwear.selftest import run_crypto_self_test

if __name__ == "__main__":
    run_crypto_self_test()
    print("miwear_v2 self-test OK")
