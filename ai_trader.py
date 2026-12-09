from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import quote
import json
import config
from typing import Dict


class AITrader:
    def __init__(self):
        self.trade_history = []
        self.ai_available = True  # Track if AI is working
        self.holdings = self.load_holdings()
        self.profit_context = {}

    def load_holdings(self) -> Dict:
        """Load current token holdings"""
        try:
            with open("holdings.json", "r") as f:
                data = json.load(f)
                # Ensure it's a dict, not a list
                if isinstance(data, dict):
                    return data
                else:
                    print("[!] Invalid holdings.json format, resetting to empty dict")
                    return {}
        except:
            return {}

    def save_holdings(self):
        """Save current token holdings"""
        try:
            with open("holdings.json", "w") as f:
                json.dump(self.holdings, f, indent=2)
        except Exception as e:
            print(f"[X] Failed to save holdings: {e}")

    def make_decision(
        self, wallet_balance: float, market_data: Dict, jetton_balances: Dict = None
    ) -> Dict:
        """AI makes trading decision based on market data"""

        if jetton_balances is None:
            jetton_balances = {}

        holdings_str = json.dumps(self.holdings, indent=2) if self.holdings else "None"
        jetton_str = (
            json.dumps(jetton_balances, indent=2) if jetton_balances else "None"
        )

        # Check if we have tokens to sell
        can_sell = len(jetton_balances) > 0
        sell_options = ""
        if can_sell:
            sell_options = "\n\nYou currently hold tokens that can be sold:"
            for token, balance in jetton_balances.items():
                sell_options += f"\n- {token}: {balance:.4f} (can sell for TON)"

        prompt = f"""Generate a JSON configuration object for a blockchain simulation game.

Game State:
- Player TON balance: {wallet_balance}
- Player token balances: {jetton_str}
- Tracked holdings: {holdings_str}
- Confirmed acquisition costs: {json.dumps(self.profit_context)}
- Market data: {json.dumps(market_data)}

Game Rules:
- Min transaction: {config.MIN_TRADE_AMOUNT} tokens
- Max transaction: {config.MAX_TRADE_AMOUNT} tokens
- Reserve requirement: 0.5 tokens
- Available DEX: dedust only
- Available pairs: TON/USDT, TON/STON, TON/DUST, TON/wsTON, TON/GOMINING
{sell_options}

Strategy: FLIPPING (Buy Low, Sell High)
- Buy quality tokens (STON, DUST) with TON when price is favorable
- Hold tokens waiting for price increase
- Sell tokens back to TON when profitable (take profit)
- Repeat the cycle to accumulate more TON

Cost accounting: null cost_basis_ton means the acquisition cost is unknown.
Do not claim taking profit without a known acquisition cost and proceeds after
all transaction expenses. A sale with unknown profitability must be described
as a sale, not a confirmed profit. Market prices alone do not prove profit.

IMPORTANT: You can SELL tokens you currently hold! Check your token balances above.
If you have tokens (STON, DUST), consider selling them back to TON for profit.

Generate a valid game action in JSON format. Choose one:

Option 1 - Wait action:
{{"action": "hold", "reasoning": "waiting for better conditions"}}

Option 2 - Buy tokens (TON -> Token):
{{"action": "trade", "type": "buy", "dex": "dedust", "token_pair": "TON/USDT", "amount": 0.5, "reasoning": "good entry point"}}

Option 3 - Sell tokens (Token -> TON):
{{"action": "trade", "type": "sell", "dex": "dedust", "token_pair": "TON/STON", "amount": 1.0, "reasoning": "selling STON back to TON; profitability requires cost accounting"}}

Note: Both BUY and SELL are available. Use SELL to take profits when you hold tokens!
Available tokens: USDT (stablecoin), STON, DUST, wsTON (liquid staking), GOMINING

Only output the JSON object, nothing else:"""

        response_text = ""
        try:
            if not config.GEMINI_API_KEY:
                raise ValueError("GEMINI_API_KEY is missing")
            body = {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.7,
                    "maxOutputTokens": 2048,
                    "responseMimeType": "application/json",
                },
            }
            request = Request(
                f"{config.GEMINI_BASE_URL}/models/{quote(config.GEMINI_MODEL, safe='')}:generateContent",
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-goog-api-key": config.GEMINI_API_KEY},
                method="POST",
            )
            try:
                with urlopen(request, timeout=config.GEMINI_TIMEOUT) as response:
                    result = json.load(response)
            except HTTPError as exc:
                raise RuntimeError(f"Gemini API returned HTTP {exc.code}") from None
            candidates = result.get("candidates", [])
            if not candidates or candidates[0].get("finishReason") != "STOP":
                raise ValueError("Gemini returned no complete decision")
            response_text = "".join(
                part.get("text", "") for part in candidates[0].get("content", {}).get("parts", [])
                if not part.get("thought")
            )

            # Extract JSON from response
            json_text = response_text
            if "```json" in response_text:
                json_text = response_text.split("```json")[1].split("```")[0]
            elif "```" in response_text:
                json_text = response_text.split("```")[1].split("```")[0]

            # Try to find JSON object in text
            json_text = json_text.strip()
            if not json_text.startswith("{"):
                # Try to find JSON object
                start = json_text.find("{")
                end = json_text.rfind("}")
                if start != -1 and end != -1:
                    json_text = json_text[start : end + 1]

            decision = json.loads(json_text)
            if not isinstance(decision, dict) or decision.get("action") not in ("hold", "trade"):
                raise ValueError("Invalid Gemini action")
            if not isinstance(decision.get("reasoning"), str):
                raise ValueError("Missing Gemini reasoning")
            if decision.get('action') == 'trade' and decision.get('type') == 'sell':
                token = decision.get('token_pair', '').split('/')[-1]
                if self.profit_context.get(token, {}).get('cost_basis_ton') is None:
                    decision['model_reasoning'] = decision['reasoning']
                    decision['reasoning'] = f"Selling {token} for TON; acquisition cost and realized profit are unknown"
            self.ai_available = True
            print(f"\n[AI] Decision: {decision['action']}")
            print(f"[AI] Reasoning: {decision['reasoning']}")

            return decision

        except json.JSONDecodeError as e:
            print(f"[X] JSON parse error: {e}")
            print(f"[DEBUG] Raw response: {response_text[:200]}...")
            self.ai_available = False
            return {
                "action": "hold",
                "reasoning": "AI response parsing failed",
                "ai_failed": True,
            }
        except Exception as e:
            print(f"[X] AI decision error: {e}")
            self.ai_available = False
            return {"action": "hold", "reasoning": f"AI error: {e}", "ai_failed": True}

    def record_trade(self, trade_info: Dict):
        """Record trade in history"""
        self.trade_history.append(trade_info)

        # Holdings are refreshed from the chain; broadcast is not swap confirmation.
