//! Use the same schedule as the React price inspector. Never assume missing cache usage is zero.
use crate::session::Call;
use serde::Deserialize;
use std::{collections::BTreeMap, sync::LazyLock};

#[derive(Deserialize)]
pub struct Rate {
    pub short: [f64; 4],
    pub long: [f64; 4],
    pub credits: [f64; 3],
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Edition {
    pub id: String,
    pub start: i64,
    pub standard_limit: u64,
    pub models: BTreeMap<String, Rate>,
}

#[derive(Deserialize)]
struct Book {
    editions: Vec<Edition>,
}

pub static EDITIONS: LazyLock<Vec<Edition>> = LazyLock::new(|| {
    serde_json::from_str::<Book>(include_str!("../../preview/src/rates.json"))
        .expect("随程序编译的费率数据无效")
        .editions
});

pub fn current() -> &'static Edition {
    EDITIONS.last().expect("费率表为空")
}

pub fn nano(rates: [f64; 4]) -> [i64; 4] {
    rates.map(|n| (n * 1000.).round_ties_even() as i64)
}

pub fn price(call: &Call) -> Option<i64> {
    let c = call.counts?;
    let catalog = current();
    let rate = catalog.models.get(&call.requested)?;
    let prices = nano(if c.inputs > catalog.standard_limit {
        rate.long
    } else {
        rate.short
    });
    let fresh = c.inputs.checked_sub(c.cached)?.checked_sub(c.writes)?;
    [fresh, c.cached, call.output, c.writes]
        .into_iter()
        .zip(prices)
        .try_fold(0_i64, |sum, (tokens, p)| {
            sum.checked_add(p.checked_mul(i64::try_from(tokens).ok()?)?)
        })
}

pub fn usd(nano: i64) -> f64 {
    nano as f64 / 1e9
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::session::Accounting;
    #[test]
    fn missing_counters_and_unknown_rates_are_not_free_calls() {
        let mut c = Call {
            requested: "gpt-6.3-astra".into(),
            output: 100,
            ..Default::default()
        };
        assert_eq!(price(&c), None);
        c.counts = Some(Accounting {
            inputs: 100,
            cached: 20,
            writes: 10,
        });
        assert_eq!(price(&c), Some(4_668_000));
        c.requested = "third-party".into();
        assert_eq!(price(&c), None);
    }
}
