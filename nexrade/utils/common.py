from datetime import datetime
import json
import math
import os
import random
import decimal
import re
from decimal import Decimal, ROUND_DOWN, ROUND_CEILING
import numpy as np
import base64
def calculate_quantities_balance(current_qty, min_per_qty, max_qty):
    """
    Calculates quantities array based on current quantity, minimum increment and maximum multiplier.
    If all positions can meet minimum quantity, splits remaining quantity equally.
    Returns integers for whole numbers and floats without trailing zeros for decimals.
    
    Args:
        current_qty (int/float/Decimal): Current available quantity
        min_per_qty (int/float/Decimal): Minimum increment allowed
        max_qty (int): Maximum number of increments allowed
    
    Returns:
        list: Array of quantities distributed according to rules
    """
    # Convert inputs to Decimal for consistent calculation
    current_qty = Decimal(str(current_qty))
    min_per_qty = Decimal(str(min_per_qty))
    
    # Determine precision from min_per_qty
    str_min = str(min_per_qty)
    decimal_places = len(str_min.split('.')[-1]) if '.' in str_min else 0
    
    quantities = [Decimal('0')] * max_qty
    
    # Return all zeros if current quantity is less than minimum
    if current_qty < min_per_qty:
        return [0] * max_qty
        
    # Put entire amount in first position if less than minimum × 2
    if current_qty < (min_per_qty * 2):
        quantities[0] = current_qty
        return [clean_number(q, decimal_places) for q in quantities]
    
    # Check if we have enough quantity for minimum in all positions
    total_min_required = min_per_qty * max_qty
    
    if current_qty >= total_min_required:
        # If we have enough for all positions, distribute equally
        base_qty = (current_qty / max_qty).quantize(Decimal('0.' + '0' * decimal_places), rounding=ROUND_DOWN)
        total_distributed = base_qty * max_qty
        remaining = current_qty - total_distributed
        
        # Distribute base quantity to all positions
        for i in range(max_qty):
            quantities[i] = base_qty
        
        # Add remainder to last position
        quantities[-1] += remaining
    else:
        # Original distribution logic when we don't have enough for all positions
        remaining_qty = current_qty
        for i in range(max_qty):
            if remaining_qty >= min_per_qty:
                if i == max_qty - 1:  # Last position
                    quantities[i] = remaining_qty
                else:
                    quantities[i] = min_per_qty
                    remaining_qty -= min_per_qty
            else:
                break
    
    return [clean_number(q, decimal_places) for q in quantities]

def clean_number(dec_num, precision):
    """
    Converts Decimal to integer if whole number, or float without trailing zeros if decimal.
    Maintains specified precision from min_per_qty.
    """
    # Convert to integer if it's a whole number
    if dec_num == dec_num.to_integral_value():
        return int(dec_num)
    
    # Convert to float with specified precision
    str_num = str(dec_num.quantize(Decimal('0.' + '0' * precision), rounding=ROUND_DOWN))
    # Remove trailing zeros after decimal point
    if '.' in str_num:
        str_num = str_num.rstrip('0').rstrip('.')
    
    return float(str_num) if '.' in str_num else int(str_num)

def str_to_date(date_string,format='%Y-%m-%d %H:%M:%S.%f'):
    return datetime.strptime(date_string, format)


def compare_date(timestamp):
    # if timestamp<0:
    #     return True
    dt_object = datetime.fromtimestamp(timestamp) 
    if dt_object<datetime.now():
        return True
    return False

def get_spread(bid,ask,per=1.3):
    if bid==0 or ask ==0:
        return 0
    spread= (ask-bid)/ask*100
    return spread

def string_leter_to_number(txt):
    # Strip non-alphanumeric chars first (digits dropped, symbols like
    # '-'/'' in BTC-USDT previously stayed as str inside sum() → TypeError).
    txt=re.sub(r"\d","",txt)
    return str(sum([int(ord(x)+97) for x in list(txt) if x.isalpha()]))


def format_decimal_price(decimal_places):
    """
    Convert a number of decimal places to a decimal price format.
    Example: 4 => 0.0001, 2 => 0.01, 1 => 0.1
    
    Args:
        decimal_places (int): Number of decimal places desired
    
    Returns:
        float: The decimal number with specified decimal places
    
    Raises:
        ValueError: If decimal_places is negative
    """
    if decimal_places < 0:
        raise ValueError("Number of decimal places cannot be negative")
    
    return 1 / (10 ** decimal_places)

def random_digits(n):
    range_start = 10**(n-1)
    range_end = (10**n)-1
    return random.randint(range_start, range_end)

def round_decimals_down(number, decimals=2):
        if not isinstance(decimals, int):
            raise TypeError("decimal places must be an integer")
        elif decimals < 0:
            raise ValueError("decimal places has to be 0 or more")
        quant = Decimal(1).scaleb(-decimals)  # 10**-decimals
        return float(Decimal(str(number)).quantize(quant, rounding=ROUND_DOWN))

def update_precision(number, precision):
    number= round_decimals_down(number,precision)
    return '{:0.0{}f}'.format(number, precision)

def caculator_quantily(amount, price, precision_qty):
    quantity = 1.0*amount/(price)
    quantity = update_precision(quantity, precision_qty)
    return quantity



def convert_to_base64_short(text: str) -> str:
    result = []
    for char in text:
        if (char.isalnum() and ord(char) < 128) or char in ['-', '_']:
            result.append(char)
        else:
            b64_str = base64.urlsafe_b64encode(char.encode('utf-8')).decode('utf-8')
            result.append(b64_str.rstrip('='))
            
    return "".join(result)

def add_percentage(number,percentage):
    return (number*(1+percentage/100))

def insert_price_non_precision(price,per):
    new_price = (1+per/100.0)*price
    percision=decimal.Decimal(str(price)).as_tuple().exponent
    percision=abs(percision)
    if percision ==-1:
        new_price =update_precision(float(new_price),0)
    else:
        new_price =update_precision(float(new_price),percision)
    return new_price


def random_int(n):
    range_start = 10**(n-1)
    range_end = (10**n)-1
    return random.randint(range_start, range_end)

def float_to_str(number):
    if number is None:
        return None
    # Decimal(str(...)) avoids the float-formatting artifacts that
    # np.format_float_positional can introduce (e.g. spurious trailing
    # digits) and preserves the shortest decimal representation of the
    # input. Returns a plain positional string (no scientific notation).
    return format(Decimal(str(number)), 'f')

def get_precision_float(float_number):
    return float_to_str(float_number)[::-1].find('.') if float_to_str(float_number)[::-1].find('.') != -1 else 0 

def decimals_from_step(step) -> int:
    """Return number of decimal places from a step value like '0.001', '1', '10', '1e-8'.

    Operates on the raw string (no float round-trip) so scientific notation and
    integer steps are handled safely without IndexError.
    """
    s = str(step).strip()
    if not s:
        return 0
    # Handle scientific notation by converting through float_to_str (positional)
    if 'e' in s or 'E' in s:
        s = float_to_str(s)
    if '.' in s:
        s = s.rstrip('0').rstrip('.')
    return len(s.split('.')[1]) if '.' in s else 0


def get_percentage_diff(previous, current):
    try:
        percentage = abs(previous - current)/max(previous, current) * 100
    except ZeroDivisionError:
        percentage =99
    return percentage

def get_percentage(percentage, number):
    return (percentage / 100) * number

def percentage_spread(a, b):
    """Calculate the percentage spread relative to the first value"""
    return (abs(a - b) / a) * 100

def get_decima_percentage(decimal_percentage, number):
    return decimal_percentage * number

def calculate_quantities(current_qty, min_per_qty, max_qty):
    """
    Calculates quantities array based on current quantity, minimum increment and maximum multiplier.
    Handles decimal and float inputs by converting to Decimal type.
    
    Args:
        current_qty (int/float/Decimal): Current available quantity
        min_per_qty (int/float/Decimal): Minimum increment allowed
        max_qty (int): Maximum number of increments allowed
    
    Returns:
        list: Array of quantities distributed according to rules
    """
    # Convert inputs to Decimal for consistent calculation
    current_qty = Decimal(str(current_qty))
    min_per_qty = Decimal(str(min_per_qty))
    
    quantities = [Decimal('0')] * max_qty
    
    # Return all zeros if current quantity is less than minimum
    if current_qty < min_per_qty:
        return [float(q) for q in quantities]  # Convert back to float for return
        
    # Put entire amount in first position if less than minimum × 2
    if current_qty < (min_per_qty * 2):
        quantities[0] = current_qty
        return [float(q) for q in quantities]  # Convert back to float for return
    
    # Distribute quantities according to pattern
    remaining_qty = current_qty
    for i in range(max_qty):
        if remaining_qty >= min_per_qty:
            if i == max_qty - 1:  # Last position
                quantities[i] = remaining_qty
            else:
                quantities[i] = min_per_qty
                remaining_qty -= min_per_qty
        else:
            break
    
    # Convert Decimal back to float for return
    return [float(q) for q in quantities]
def replace_env_vars(value):
    if isinstance(value, str) and value.startswith("os.environ["):
        # Extract the environment variable name
        env_var = value.split("'")[1]
        return os.environ.get(env_var, "")
    elif isinstance(value, dict):
        return {k: replace_env_vars(v) for k, v in value.items()}
    elif isinstance(value, list):
        return [replace_env_vars(v) for v in value]
    else:
        return value
    
def calculate_close_position_quantity(current_qty, size_multiplier, qty_step):
    """Convert signed contracts to a valid close-order quantity.

    KuCoin positions report ``current_qty`` in contracts, while the order
    quantity must be expressed in base tokens and aligned to ``qty_step``.
    Decimal arithmetic prevents binary floating-point artifacts such as
    ``0.6000000000000001`` from being sent to the exchange.

    Args:
        current_qty: Signed position size in contracts.
        size_multiplier: Base-token amount represented by one contract.
        qty_step: Valid order-quantity increment.

    Returns:
        float: Absolute base-token quantity rounded down to ``qty_step``.
    """
    current_qty = abs(Decimal(str(current_qty)))
    size_multiplier = Decimal(str(size_multiplier))
    qty_step = Decimal(str(qty_step))

    quantity = current_qty * size_multiplier
    if qty_step > 0:
        quantity = (quantity / qty_step).to_integral_value(rounding=ROUND_DOWN) * qty_step

    return float(quantity)


def calculate_contract_quantity(amount, price, contract_size, round_down=True):
    """Convert a quote budget to a whole contract count (the inverse of
    ``calculate_close_position_quantity``).

    Rounds in CONTRACT space, never in coin space. A contract-denominated
    venue takes whole contracts but its ``qtyPrecision`` counts contract
    decimals, so feeding that precision to a coin-space helper truncates the
    budget first: 10 USDT at 307.17 is 0.0325 BCH, which ``round(..., 0)``
    flattens to 0 even though it covers 3 contracts of 0.01 BCH.

    Decimal arithmetic avoids the float artifact where ``int(0.7 / 0.1)``
    lands on 6 instead of 7 (SOL/AVAX/BNB/LINK all have a 0.1 contract
    size, so that is a real one-contract miss).

    Args:
        amount: Budget in quote currency.
        price: Last price.
        contract_size: Base coin per contract (``sizeMultiplier``).
        round_down: Floor by default so the order never exceeds ``amount``.
            Pass False to ceil, which is what a full close needs.

    Returns:
        int: Whole contracts. 0 when the budget cannot afford a single one.
    """
    contract_size = Decimal(str(contract_size))
    if contract_size <= 0 or not price:
        return 0
    contracts = Decimal(str(amount)) / Decimal(str(price)) / contract_size
    rounding = ROUND_DOWN if round_down else ROUND_CEILING
    return max(0, int(contracts.to_integral_value(rounding=rounding)))


def adjust_quantity(quantity, size_multiplier, qty_precision):
    """
    Adjusts the quantity to be divisible by size_multiplier,
    rounding to the nearest valid quantity (up or down),
    and applies the specified precision.
    """
    # Set decimal precision
    decimal.getcontext().prec = qty_precision + 1  # +1 for rounding calculations

    # Convert inputs to Decimal for precise calculations
    quantity = decimal.Decimal(str(quantity))
    size_multiplier = decimal.Decimal(str(size_multiplier))
    
    # Calculate the remainder
    remainder = quantity % size_multiplier
    
    # If the quantity is already divisible by size_multiplier, just apply precision
    if remainder == 0:
        return round(quantity, qty_precision)
    
    # Calculate the quantity rounded down and up
    quantity_down = quantity - remainder
    quantity_up = quantity_down + size_multiplier
    
    # Determine which adjusted quantity is closer to the original
    if (quantity - quantity_down) < (quantity_up - quantity):
        adjusted_quantity = quantity_down
    else:
        adjusted_quantity = quantity_up
    
    # Apply the specified precision
    return round(adjusted_quantity, qty_precision)


def calculate_quantity_plus(amount, last_price, qty_precision, size_multiplier):
    """
    Calculates the quantity based on the amount and last price,
    adjusts it to be divisible by size_multiplier,
    and applies the specified precision.
    """
    # Set decimal precision
    decimal.getcontext().prec = qty_precision + 10  # Extra precision for intermediate calculations

    # Convert inputs to Decimal for precise calculations
    amount = decimal.Decimal(str(amount))
    last_price = decimal.Decimal(str(last_price))
    size_multiplier = decimal.Decimal(str(size_multiplier))

    # Calculate initial quantity
    initial_quantity = amount / last_price

    # Round down to the nearest multiple of size_multiplier
    quantity = (initial_quantity // size_multiplier) * size_multiplier

    # If the rounded down quantity is too small, round up instead
    if quantity < initial_quantity:
        quantity += size_multiplier

    # Apply the specified precision
    return round(quantity, qty_precision)

def get_token_name(symbol):
    regex = r"(BTC|USDT|USDC|DAI|ETH|USD|EUR|BRL)$"
    return re.sub(regex, "", symbol, 0, re.MULTILINE)


def qty_from_tick_size(qty, qty_tick_size):
    """
    Fix quantity to be a multiple of qty_tick_size

    Args:
        qty: The desired quantity
        qty_tick_size: The minimum quantity increment allowed

    Returns:
        Fixed quantity as a multiple of qty_tick_size
    """

    if qty_tick_size ==0:
        return qty
    # Round down to nearest multiple of tick size. Decimal avoids the
    # float-floor artifact (0.3 // 0.1 == 2.9999... → shipped one tick
    # small and returned dirty floats like 0.6000000000000001).
    tick = Decimal(str(qty_tick_size))
    fixed_qty = (Decimal(str(qty)) // tick) * tick
    places = -tick.as_tuple().exponent if tick.as_tuple().exponent < 0 else 0
    return float(fixed_qty.quantize(Decimal(1).scaleb(-places), rounding=ROUND_DOWN))


def min_trade_quantity(minTradeAmount,currentQty,lastPrice):
    try:
        if lastPrice != None:
            return minTradeAmount/float(lastPrice)
    except (TypeError, ValueError, ZeroDivisionError):
        return currentQty

def compare_price(isLong,reduce,temp_price,current_price,current_change_per=0):
    if temp_price ==None:
        return current_price
    temp_price=float(temp_price)
    current_price=float(current_price)
    if isLong:
        #Open
        if temp_price<current_price*(1-current_change_per/100) and not reduce:
            current_price = temp_price
        #Close
        elif temp_price>current_price*(1+current_change_per/100) and  reduce:
            current_price = temp_price
    elif not isLong:
        #Open
        if temp_price>current_price*(1+current_change_per/100) and not reduce:
            current_price=temp_price
        #Close
        elif temp_price<current_price*(1-current_change_per/100) and reduce:
            current_price=temp_price
    return current_price

def fibonacci_percentage(amount, base_percent=0.1, base_amount=10):
    def get_fibonacci(n):
        if n <= 1:
            return 1
        a, b = 1, 1
        for _ in range(n - 1):
            a, b = b, a + b
        return b
    
    tier = int(amount / base_amount)
    total_percentage = 0
    
    for i in range(tier):
        fib = get_fibonacci(i)
        total_percentage += base_percent * fib
    
    return total_percentage
