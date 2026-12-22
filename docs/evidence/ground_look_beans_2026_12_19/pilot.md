# Pilot (3 validation photos), 2026-12-19

| photo | true | scorer | cost | tokens in | tokens out |
|---|---|---|---|---|---|
| healthy/healthy_val.0.jpg | healthy | other | $0.02562 | 1404 | 1000 |
| angular_leaf_spot/angular_leaf_spot_val.0.jpg | angular_leaf_spot | angular_leaf_spot | $0.02720 | 1404 | 1079 |
| bean_rust/bean_rust_val.0.jpg | bean_rust | both | $0.02948 | 1404 | 1193 |

Spent $0.0823; per photo mean $0.02743, sd $0.00194; projection for 128 photos $3.51 (band $3.01-$4.01); under the $5.50 line, so the test runs with --cap-usd 6.41 ($6.50 minus the pilot).
Stop rules: every answer parsed with all fields; each label matches a reading by eye under the frozen rules (bean_rust_val.0 names rust as most likely and angular leaf spot as possible, so 'both'); one photo labelled right; most output tokens 1,193 of 8,096.
