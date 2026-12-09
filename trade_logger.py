"""Persistent trade history and inventory accounting from confirmed fills."""
import json
from pathlib import Path
from datetime import datetime
from decimal import Decimal
from uuid import uuid4
import config


def ton(nano):
    return format(Decimal(nano) / 1_000_000_000, 'f')


def record_status(record):
    status = record.get('status', 'legacy')
    if status == 'submitted' and not record.get('message_hash'):
        return 'legacy'
    if status == 'confirmed' and not record.get('fill'):
        return 'legacy'
    return status if status in ('submitted', 'confirmed', 'failed', 'simulated') else 'legacy'


class TradeLogger:
    def __init__(self, log_file='trades.json'):
        self.log_file = Path(log_file)
        self.trades = self._load_trades()
        self.session_ids = set()
        self.positions = {}
        self._rebuild_positions()

    def _load_trades(self):
        if not self.log_file.exists():
            return []
        with self.log_file.open(encoding='utf-8') as stream:
            data = json.load(stream)
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            raise ValueError('Invalid trade history; refusing to overwrite it')
        return data

    def _save_trades(self):
        temporary = self.log_file.with_suffix(self.log_file.suffix + '.tmp')
        temporary.write_text(json.dumps(self.trades, indent=2, ensure_ascii=False), encoding='utf-8')
        temporary.replace(self.log_file)

    def log_trade(self, trade_data):
        record = dict(trade_data)
        record.setdefault('id', uuid4().hex)
        record['logged_at'] = datetime.now().isoformat()
        self.trades.append(record)
        self.session_ids.add(record['id'])
        self._rebuild_positions()
        self._save_trades()
        return record

    def update_trade(self, trade_id, fill):
        record = next(item for item in self.trades if item.get('id') == trade_id)
        record['status'] = fill['status']
        record['fill'] = dict(fill)
        self._rebuild_positions()
        self._save_trades()
        return record

    def pending(self):
        return [item for item in self.trades if item.get('status') == 'submitted' and item.get('message_hash')]

    def _rebuild_positions(self):
        self.positions = {}
        for record in self.trades:
            if record.get('status') != 'confirmed' or not record.get('fill'):
                continue
            token = record['token_pair'].split('/')[1]
            key = (record.get('owner', ''), token)
            position = self.positions.setdefault(key, {'quantity_raw': 0, 'cost_nano': 0})
            before = record.get('token_balance_before_raw')
            if before is None or int(before) != position['quantity_raw']:
                position.update(quantity_raw=int(before or 0), cost_nano=None)
            fill = record['fill']
            record['realized_pnl_nano'] = None
            record['cost_basis_nano'] = None
            if record['type'] == 'buy':
                outlay = -int(fill['wallet_delta_nano'])
                if outlay < 0:
                    position['cost_nano'] = None
                elif position['cost_nano'] is not None:
                    position['cost_nano'] += outlay
                position['quantity_raw'] += int(fill['output_raw'])
            else:
                sold = int(fill['input_raw'])
                quantity = position['quantity_raw']
                if position['cost_nano'] is not None and 0 < sold <= quantity:
                    basis = position['cost_nano'] * sold // quantity
                    record['cost_basis_nano'] = basis
                    record['realized_pnl_nano'] = int(fill['wallet_delta_nano']) - basis
                    position['cost_nano'] -= basis
                else:
                    position['cost_nano'] = None
                position['quantity_raw'] = max(0, quantity - sold)
                if position['quantity_raw'] == 0:
                    position['cost_nano'] = 0

    def profit_context(self, balances, owner=''):
        result = {}
        for token, balance in balances.items():
            decimals = config.TOKEN_DECIMALS.get(token, 9)
            quantity = int(Decimal(str(balance)) * 10**decimals)
            position = self.positions.get((owner, token), {})
            cost = position.get('cost_nano') if position.get('quantity_raw') == quantity else None
            result[token] = {'quantity': str(balance), 'cost_basis_ton': ton(cost) if cost is not None else None}
        return result

    def get_stats(self, session=False):
        trades = [r for r in self.trades if not session or r.get('id') in self.session_ids]
        counts = dict.fromkeys(('confirmed', 'submitted', 'simulated', 'failed', 'legacy'), 0)
        units = {}
        turnover = fees = costs = failed_costs = pnl = known_sales = unknown_sales = 0
        dexes = {}
        for record in trades:
            status = record_status(record)
            counts[status] += 1
            if status == 'failed' and record.get('fill'):
                fees += int(record['fill']['network_fee_nano'])
                failed_costs += -int(record['fill']['wallet_delta_nano'])
                costs += -int(record['fill']['wallet_delta_nano'])
            if status != 'confirmed':
                continue
            fill = record['fill']
            token = record['token_pair'].split('/')[1]
            buying = record['type'] == 'buy'
            symbol = 'TON' if buying else token
            decimals = 9 if buying else config.TOKEN_DECIMALS[token]
            units[symbol] = units.get(symbol, Decimal(0)) + Decimal(fill['input_raw']) / 10**decimals
            gross = int(fill['input_raw'] if buying else fill['output_raw'])
            turnover += gross
            fees += int(fill['network_fee_nano'])
            costs += (-int(fill['wallet_delta_nano']) - gross if buying
                      else gross - int(fill['wallet_delta_nano']))
            dex = record.get('dex', 'unknown')
            dexes[dex] = dexes.get(dex, 0) + 1
            if not buying:
                value = record.get('realized_pnl_nano')
                if value is None:
                    unknown_sales += 1
                else:
                    known_sales += 1
                    pnl += value
        return {'total_records': len(trades), 'total_trades': counts['confirmed'], 'statuses': counts,
                'ton_turnover_nano': turnover, 'network_fees_nano': fees, 'wallet_costs_nano': costs,
                'failed_costs_nano': failed_costs,
                'realized_pnl_nano': pnl if known_sales else None, 'unknown_pnl_sales': unknown_sales,
                'input_volumes': {unit: format(amount, 'f') for unit, amount in units.items()},
                'dexes_used': dexes}

    def print_stats(self):
        for label, session in (('Current session', True), ('All history', False)):
            stats = self.get_stats(session=session)
            print(f"[STATS] {label}: {stats['total_records']} records; {stats['statuses']}")
            print(f"  Confirmed TON turnover: {ton(stats['ton_turnover_nano'])} TON")
            print(f"  Confirmed input volumes: {stats['input_volumes']}")
            print(f"  Network fees: {ton(stats['network_fees_nano'])} TON; "
                  f"all transaction expenses: {ton(stats['wallet_costs_nano'])} TON")
            print(f"  Failed transaction costs: {ton(stats['failed_costs_nano'])} TON")
            value = stats['realized_pnl_nano']
            print(f"  Realized PnL: {ton(value) + ' TON' if value is not None else 'unknown'}; "
                  f"sales with unknown cost basis: {stats['unknown_pnl_sales']}")

    def print_history(self, limit=10):
        for record in reversed(self.trades[-limit:]):
            token = record.get('token_pair', '').split('/')[-1]
            unit = token if record.get('type') == 'sell' else 'TON'
            print(f"{record.get('timestamp', 'N/A')} {record.get('type', 'unknown')} "
                  f"{record.get('amount', 0)} {unit}; status={record_status(record)}")
            if record.get('realized_pnl_nano') is not None:
                print(f"  Realized PnL: {ton(record['realized_pnl_nano'])} TON")
        self.print_stats()


if __name__ == '__main__':
    TradeLogger().print_history()
