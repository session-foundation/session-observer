#!/usr/bin/env python3

import flask
from datetime import datetime, timedelta, timezone
import babel.dates
import json
import sys
import statistics
import string
import requests
import time
import base64
import decimal
from base64 import b32encode, b16decode
from werkzeug.routing import BaseConverter
from pygments import highlight
from pygments.lexers import JsonLexer
from pygments.formatters import HtmlFormatter
import subprocess
import qrcode
from io import BytesIO
import pysodium
import nacl.encoding
import nacl.hash
import base58
import enum
import secrets
from Cryptodome.Hash import keccak
import os
try:
    import geoip2.database
    import geoip2.errors
except ImportError:
    geoip2 = None  # optional: without it the country is shown as unknown
import config
import local_config
from lmq import FutureJSON, omq_connection

class NetworkType(enum.Enum):
    Nil      = 0
    Mainnet  = 1
    Stagenet = 2

class ObserverSessionCache:
    # Cache that is stored in the flash.session object which persists across different requests.
    # This cache holds onto retrieved values and only periodically re-queries the values when a
    # certain time has elapsed since the last query.
    network_type:                           NetworkType = NetworkType.Nil
    circ_supply:                            int         = 0
    circ_supply_last_query_ts:              float       = 0
    reward_pool_sesh_balance:               float       = 0
    reward_pool_sesh_balance_last_query_ts: float       = 0
    sn_rewards_sesh_balance:                float       = 0
    sn_rewards_sesh_balance_last_query_ts:  float       = 0
    num_sn_awaiting_contrib:                int         = 0
    num_sn_awaiting_contrib_last_query_ts:  float       = 0

    def to_dict(self):
        result: dict = {
            'network_type':                           self.network_type.name,
            'circ_supply':                            self.circ_supply,
            'circ_supply_last_query_ts':              self.circ_supply_last_query_ts,
            'reward_pool_sesh_balance':               self.reward_pool_sesh_balance,
            'reward_pool_sesh_balance_last_query_ts': self.reward_pool_sesh_balance_last_query_ts,
            'sn_rewards_sesh_balance':                self.sn_rewards_sesh_balance,
            'sn_rewards_sesh_balance_last_query_ts':  self.sn_rewards_sesh_balance_last_query_ts,
            'num_sn_awaiting_contrib':                self.num_sn_awaiting_contrib,
            'num_sn_awaiting_contrib_last_query_ts':  self.num_sn_awaiting_contrib_last_query_ts,
        }
        return result

    @classmethod
    def from_dict(cls, data):
        result: ObserverSessionCache                  = ObserverSessionCache()
        result.network_type                           = NetworkType[data['network_type']] if 'network_type' in data else NetworkType.Nil
        result.circ_supply                            = data['circ_supply']
        result.circ_supply_last_query_ts              = data['circ_supply_last_query_ts']
        result.reward_pool_sesh_balance               = data['reward_pool_sesh_balance']
        result.reward_pool_sesh_balance_last_query_ts = data['reward_pool_sesh_balance_last_query_ts']
        result.sn_rewards_sesh_balance                = data['sn_rewards_sesh_balance']
        result.sn_rewards_sesh_balance_last_query_ts  = data['sn_rewards_sesh_balance_last_query_ts']
        result.num_sn_awaiting_contrib                = data['num_sn_awaiting_contrib']
        result.num_sn_awaiting_contrib_last_query_ts  = data['num_sn_awaiting_contrib_last_query_ts']
        return result

class ContractSESHBalances:
    reward_pool_sesh_balance: int = 0
    sn_rewards_sesh_balance:  int = 0

class HTMLRenderState:
    # Mega struct containing the data used to render HTML via Jinja
    balances:                ContractSESHBalances = ContractSESHBalances()
    sesh_circ_supply_atoms:  int                  = 0
    num_sn_awaiting_contrib: int                  = 0
    sn_rewards_addr:         str                  = ""
    sn_contrib_factory:      str                  = ""
    rewards_pool_addr:       str                  = ""
    sesh_token_addr:         str                  = ""
    staking_portal_url:      str                  = ""
    arbiscan_url:            str                  = ""

SESH_DECIMALS:              int = 9
OBSERVER_SESSION_CACHE_KEY: str = 'observer_session_cache'

# Initialize GeoIP database reader
geoip_reader = None
geoip_db_path = os.path.join(os.path.dirname(__file__), 'GeoLite2-Country.mmdb')
if geoip2 and os.path.exists(geoip_db_path):
    try:
        geoip_reader = geoip2.database.Reader(geoip_db_path)
    except Exception as e:
        print(f"Warning: Failed to load GeoIP database: {e}", file=sys.stderr)

def get_country_code(ip_address):
    """Get ISO country code from IP address. Returns None if not found or database not available."""
    if not geoip_reader or not ip_address:
        return None
    try:
        response = geoip_reader.country(ip_address)
        return response.country.iso_code
    except (geoip2.errors.AddressNotFoundError, ValueError, AttributeError):
        return None

# Make a dict of config.* to pass to templating
conf = {x: getattr(config, x) for x in dir(config) if not x.startswith('__')}

git_rev = subprocess.run(["git", "rev-parse", "--short=9", "HEAD"], stdout=subprocess.PIPE, text=True)
if git_rev.returncode == 0:
    git_rev = git_rev.stdout.strip()
else:
    git_rev = "(unknown)"

app                             = flask.Flask(__name__)
app.secret_key                  = secrets.token_hex(16)
app.jinja_options['extensions'] = ['jinja2.ext.loopcontrols']

class Hex64Converter(BaseConverter):
    def __init__(self, url_map):
        super().__init__(url_map)
        self.regex = "[0-9a-fA-F]{64}"

app.url_map.converters['hex64'] = Hex64Converter

@app.template_filter('format_datetime')
def format_datetime(value, format='long'):
    return babel.dates.format_datetime(value, format, tzinfo=babel.dates.get_timezone('UTC'))

@app.template_filter('from_timestamp')
def from_timestamp(value):
    return datetime.fromtimestamp(value, tz=timezone.utc)

@app.template_filter('ago')
def datetime_ago(value):
    delta = datetime.now(timezone.utc) - value
    disp=''
    if delta.days < 0:
        delta = -delta
        disp += '-'
    if delta.days > 0:
        disp += '{}d '.format(delta.days)
    disp += '{:d}:{:02d}:{:02d}'.format(delta.seconds // 3600, delta.seconds // 60 % 60, delta.seconds % 60)
    return disp

@app.template_filter('country_flag')
def country_flag(country_code):
    """Convert ISO 3166-1 alpha-2 country code to flag emoji."""
    if not country_code or len(country_code) != 2:
        return '❓'
    # Unicode flag emojis are made by combining Regional Indicator Symbol letters
    # Offset from 'A' is 0x1F1E6, so 'A' = 0x1F1E6, 'B' = 0x1F1E7, etc.
    country_code = country_code.upper()
    return ''.join(chr(0x1F1E6 + ord(c) - ord('A')) for c in country_code)


@app.template_filter('reltime')
def relative_time(seconds, two_part=False, in_ago=True, neg_is_now=False):
    if isinstance(seconds, timedelta):
        seconds = seconds.seconds + 86400*seconds.days

    ago = False
    if seconds == 0 or (neg_is_now and seconds < 0):
        return 'now'
    elif seconds < 0:
        seconds = -seconds
        ago = True

    if two_part:
        if seconds < 3600:
            delta = '{:.0f} minutes {:.0f} seconds'.format(seconds//60, seconds%60//1)
        elif seconds < 24 * 3600:
            delta = '{:.0f} hours {:.1f} minutes'.format(seconds//3600, seconds%3600/60)
        elif seconds < 10 * 86400:
            delta = '{:.0f} days {:.1f} hours'.format(seconds//86400, seconds%86400/3600)
        else:
            delta = '{:.1f} days'.format(seconds / 86400)
    elif seconds < 90:
        delta = '{:.0f} seconds'.format(seconds)
    elif seconds < 90 * 60:
        delta = '{:.1f} minutes'.format(seconds / 60)
    elif seconds < 36 * 3600:
        delta = '{:.1f} hours'.format(seconds / 3600)
    elif seconds < 99.5 * 86400:
        delta = '{:.1f} days'.format(seconds / 86400)
    else:
        delta = '{:.0f} days'.format(seconds / 86400)

    return delta if not in_ago else delta + ' ago' if ago else 'in ' + delta

@app.template_filter('roundish')
def filter_round(value):
    return ("{:.0f}" if value >= 100 or isinstance(value, int) else "{:.1f}" if value >= 10 else "{:.2f}").format(value)

@app.template_filter('chop0')
def filter_chop0(value):
    value = str(value)
    if '.' in value:
        return value.rstrip('0').rstrip('.')
    return value

si_suffix = ['', 'k', 'M', 'G', 'T', 'P', 'E', 'Z', 'Y']
@app.template_filter('si')
def format_si(value):
    i = 0
    while value >= 1000 and i < len(si_suffix) - 1:
        value /= 1000
        i += 1
    return filter_round(value) + '{}'.format(si_suffix[i])

@app.template_filter('cash')
def format_oxen(atomic, tag_name='SESH', tag=True, fixed=False, decimals=9, zero=None, formatted=False):
    """Formats an atomic current value as a human currency value.
    tag - if False then don't append "<tag_name>"
    fixed - if True then don't strip insignificant trailing 0's and '.'
    decimals - at how many decimal we should round; the default is full precision
    fixed - if specified, replace 0 with this string
    """
    if atomic == 0 and zero:
        disp = zero
    elif formatted:
        disp = "{{:,.{}f}}".format(decimals).format(int(atomic) * 1e-9)
        if not fixed and decimals > 0:
            disp = disp.rstrip('0').rstrip('.')

    else:
        disp = "{{:.{}f}}".format(decimals).format(int(atomic) * 1e-9)
        if not fixed and decimals > 0:
            disp = disp.rstrip('0').rstrip('.')

    if tag:
        disp += ' ' + tag_name
    return disp

@app.template_filter('thousands_comma')
def thousands_comma(str):
    return "{:,}".format(str)

@app.template_filter('dot_truncate')
def dot_truncate(string: str, size: int = 3):
    result: str = string
    if len(string) > size:
        result = string[:size + 1] + ".."
    return result

@app.template_filter('bigint_to_hex')
def bigint_to_hex(num: int):
    result: str = hex(num)[2:]
    return result

@app.template_filter('percent')
def percent(num, total, decimals=2):
    if total == 0:
        return "N/A"
    return "{:.{}f}%".format((num / total) * 100, decimals)

# For some inexplicable reason some hex fields are provided as array of byte integer values rather
# than hex.  This converts such a monstrosity to hex.
@app.template_filter('bytes_to_hex')
def bytes_to_hex(b):
    return "".join("{:02x}".format(x) for x in b)

@app.template_filter('base32z')
def base32z(hex):
    return b32encode(b16decode(hex, casefold=True)).translate(
            bytes.maketrans(
                b'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567',
                b'ybndrfg8ejkmcpqxot1uwisza345h769')).decode().rstrip('=')


@app.template_filter('ellipsize')
def ellipsize(string, leading=10, trailing=5, ellipsis='...'):
    if len(string) <= leading + trailing + 3:
        return string
    return string[0:leading] + ellipsis + ('' if not trailing else string[-trailing:])

@app.after_request
def add_global_headers(response):
    for k, v in {
            'Cache-Control': 'no-store',
            'Access-Control-Allow-Origin': '*',
            }.items():
        if k not in response.headers:
            response.headers[k] = v
    return response

@app.route('/style.css')
def css():
    return flask.send_from_directory('static', 'style.css')


def get_sns_future(omq, oxend):
    return FutureJSON(omq, oxend, 'rpc.get_service_nodes', 5,
            args={
                'all': False,
                'fields': { x: True for x in ('service_node_pubkey', 'requested_unlock_height', 'last_reward_block_height',
                    'last_reward_transaction_index', 'active', 'funded', 'earned_downtime_blocks',
                    'service_node_version', 'contributors', 'total_contributed', 'total_reserved',
                    'staking_requirement', 'portions_for_operator', 'operator_address', 'pubkey_ed25519',
                    'last_uptime_proof', 'state_height', 'swarm_id', 'public_ip') } })

def get_sns(sns_future, info_future):
    info = info_future.get()
    active_sns, inactive_sns = [], []
    sn_states = sns_future.get()
    sn_states = sn_states['service_node_states'] if 'service_node_states' in sn_states else []
    for sn in sn_states:
        sn['contribution_open'] = sn['staking_requirement'] - sn.get('total_reserved', sn['total_contributed'])
        sn['contribution_required'] = sn['staking_requirement'] - sn['total_contributed']
        sn['num_contributions'] = sum(len(x['locked_contributions']) for x in sn['contributors'] if 'locked_contributions' in x)

        # Add country code based on public IP
        if 'public_ip' in sn and sn['public_ip']:
            sn['country_code'] = get_country_code(sn['public_ip'])
        else:
            sn['country_code'] = None

        if sn['active']:
            active_sns.append(sn)
        elif sn['funded']:
            sn['decomm_blocks_remaining'] = max(sn['earned_downtime_blocks'], 0)
            sn['decomm_blocks'] = info['height'] - sn['state_height']
            inactive_sns.append(sn)
    return active_sns, inactive_sns


def get_quorums_future(omq, oxend, height):
    return FutureJSON(omq, oxend, 'rpc.get_quorum_state', 30,
            args={ 'start_height': height-55, 'end_height': height })


def get_quorums(quorums_future):
    qkey = ["obligation", "checkpoint", "blink", "pulse"]
    quo = {x: [] for x in qkey}

    quorums = quorums_future.get()
    quorums = quorums['quorums'] if 'quorums' in quorums else []
    for q in quorums:
        if q['quorum_type'] <= len(qkey):
            quo[qkey[q['quorum_type']]].append(q)
        else:
            print("Something getting wrong in quorums: found unknown quorum_type={}".format(q['quorum_type']), file=sys.stderr)
    return quo

def get_mempool_future(omq, oxend):
    return FutureJSON(omq, oxend, 'rpc.get_transaction_pool', 5, args={"tx_extra":True, "tx_extra_raw": True, "stake_info":True})

def parse_mempool(mempool_future):
    # mempool RPC return values are about as nasty as can be.  For each mempool tx, we get back
    # *both* binary+hex encoded values and JSON-encoded values slammed into a string, which means we
    # have to invoke an *extra* JSON parser for each tx.  This is terrible.
    mp = mempool_future.get()

    # Oxen 10 and earlier return as 'transactions', 11+ returns 'txs' to unify with the
    # `get_transactions` endpoint, so rewrite the Oxen 10 response to look like oxen 11+:
    if 'transactions' in mp:
        rename = {
                'id_hash': 'tx_hash',
                'blob_size': 'size',
                'max_used_block_id_hash': 'max_used_block',
                'max_used_block_height': 'max_used_height',
                'last_failed_id_hash': 'last_failed_hash',
                'receive_time': 'received_timestamp',
                'tx_blob': 'data',
        }
        for tx in mp['transactions']:
            # Apparently, in Oxen 10 and earlier, *some* tx info is in the outer request, and *some*
            # other info is inside a double-encoded "tx_json", so we have to merge them together.
            # This is truly horrible, even by Monero standards.
            info = json.loads(tx["tx_json"])
            info['tx_extra_raw'] = bytes_to_hex(info['extra'])
            del info['extra']
            tx.update(info)

            for from_k, to_k in rename.items():
                tx[to_k] = tx.pop(from_k)

        mp['txs'] = mp.pop('transactions')

    if 'txs' in mp:
        # If we have a cached value we have already sorted it
        if '_sorted' not in mp:
            mp['txs'].sort(key=lambda tx: (tx['received_timestamp'], tx['tx_hash']))
            mp['_sorted'] = True
    else:
        mp['txs'] = []
    return mp

def get_arbitrum_events_paginated(count_limit=500, skip=0):
    events = []
    pagination = { 'total': 0 }
    if len(config.staking_portal_url) > 0:
        res = requests.get(config.staking_portal_url + "/api/ssb/events/" + str(count_limit) + "/" + str(skip)).json()
        events = res.get("events")
        if events is None:
            return events, pagination
        pagination = res.get("pagination")
    return events, pagination

@app.context_processor
def template_globals():
    now = datetime.now(timezone.utc)
    return {
        'config': conf,
        'server': {
            'datetime': now,
            'timestamp': now.timestamp(),
            'revision': git_rev,
        },
    }

@app.route('/page/<int:page>')
@app.route('/page/<int:page>/<int:per_page>')
@app.route('/event-page/<int:event_page>')
@app.route('/event-page/<int:event_page>/<int:per_event_page>')
@app.route('/range/<int:first>/<int:last>')
@app.route('/autorefresh/<int:refresh>')
@app.route('/v<int:style>') # debug while mucking with stylesheets
@app.route('/')
def main(refresh=None, page=0, per_page=None, first=None, last=None, style=None, event_page=0, per_event_page=None):
    omq, oxend = omq_connection()

    inforeq     = FutureJSON(omq, oxend, 'rpc.get_info', 1)
    stake       = FutureJSON(omq, oxend, 'rpc.get_staking_requirement', 10)
    base_fee    = FutureJSON(omq, oxend, 'rpc.get_fee_estimate', 10)
    hfinfo      = FutureJSON(omq, oxend, 'rpc.hard_fork_info', 10)
    accrued     = FutureJSON(omq, oxend, 'rpc.get_accrued_batched_earnings', 1)
    mempool     = get_mempool_future(omq, oxend)
    sns         = get_sns_future(omq, oxend)
    checkpoints = FutureJSON(omq, oxend, 'rpc.get_checkpoints', args={"count": 3})

    # This call is slow the first time it gets called in oxend but will be fast after that, so call
    # it with a very short timeout.  It's also an admin-only command, so will always fail if we're
    # using a restricted RPC interface.
    coinbase = FutureJSON(omq, oxend, 'admin.get_coinbase_tx_sum', 10, timeout=1, fail_okay=True,
            args={"height":0, "count":2**31-1})

    custom_per_page = ''
    if per_page is None or per_page <= 0 or per_page > config.max_blocks_per_page:
        per_page = config.blocks_per_page
    else:
        custom_per_page = '/{}'.format(per_page)

    custom_per_event_page = ''
    if per_event_page is None or per_event_page <= 0 or per_event_page > config.max_blocks_per_page:
        per_event_page = config.blocks_per_page
    else:
        custom_per_event_page = '/{}'.format(per_event_page)

    # We have some chained request dependencies here and below, so get() them as needed; all other
    # non-dependent requests should already have a future initiated above so that they can
    # potentially run in parallel.
    info             = inforeq.get()
    height           = info['height']
    info['testnet']  = info['nettype'] == 'testnet'
    info['stagenet'] = info['nettype'] == 'stagenet'
    info['devnet']   = info['nettype'] == 'devnet'

    # Permalinked block range:
    if first is not None and last is not None and 0 <= first <= last and last <= first + 99:
        start_height, end_height = first, last
        if end_height - start_height + 1 != per_page:
            per_page = end_height - start_height + 1;
            custom_per_page = '/{}'.format(per_page)
        if start_height > height:
            flask.abort(404)
        # We generally can't get a perfect page number because our range (e.g. 5-14) won't line up
        # with pages (e.g. 10-19, 0-19), so just get as close as we can.  Next/Prev page won't be
        # quite right, but they'll be within half a page.
        page = round((height - 1 - end_height) / per_page)
    else:
        end_height = max(0, height - per_page*page - 1)
        start_height = max(0, end_height - per_page + 1)

    blocks = FutureJSON(omq, oxend, 'rpc.get_block_headers_range', cache_key='main', args={
        'start_height': start_height,
        'end_height': end_height,
        'get_tx_hashes': True,
        }).get()['headers']

    arbitrum_events, arbitrum_events_pagination = get_arbitrum_events_paginated(count_limit=min(per_event_page,config.max_blocks_per_page), skip=event_page*per_event_page)

    # If 'txs' is already there then it is probably left over from our cached previous call through
    # here.
    if blocks and 'txs' not in blocks[0]:
        txids = []
        for b in blocks:
            b['txs'] = []
            if 'miner_tx_hash' in b and b['miner_tx_hash']:
                txids.append(b['miner_tx_hash'])
            if 'tx_hashes' in b:
                txids += b['tx_hashes']
        if txids:
            txs = parse_txs(tx_req(omq, oxend, txids, cache_key='recent').get())
            i = 0
            for tx in txs:
                if 'vin' in tx and len(tx['vin']) == 1 and 'gen' in tx['vin'][0]:
                    tx['coinbase'] = True
                # TXs should come back in the same order so we can just skip ahead one when the block
                # height changes rather than needing to search for the block
                if blocks[i]['height'] != tx['block_height']:
                    i += 1
                    while i < len(blocks) and blocks[i]['height'] != tx['block_height']:
                        i += 1
                    if i >= len(blocks):
                        print("Something getting wrong: have leftover txes")
                        break
                blocks[i]['txs'].append(tx)

    # Clean up the SN data a bit to make things easier for the templates
    active_sns, inactive_sns = get_sns(sns, inforeq)

    accrued = accrued.get()
    accrued_total = (
            sum(amt for _, amt in accrued['balances'].items()) if 'balances' in accrued else
            sum(accrued['amounts']))

    render_state: HTMLRenderState = get_render_state()
    return flask.render_template('index.html',
            info=info,
            render_state=render_state,
            stake=stake.get(),
            fees=base_fee.get(),
            emission=coinbase.get(),
            accrued_total=accrued_total,
            hf=hfinfo.get(),
            active_sns=active_sns,
            active_swarms=len(set(x['swarm_id'] for x in active_sns)),
            inactive_sns=inactive_sns,
            blocks=blocks,
            arbitrum_events=arbitrum_events,
            arbitrum_events_pagination=arbitrum_events_pagination,
            block_size_median=statistics.median(b['block_size'] for b in blocks),
            page=page,
            per_page=per_page,
            event_page=event_page,
            per_event_page=per_event_page,
            custom_per_page=custom_per_page,
            custom_per_event_page=custom_per_event_page,
            mempool=parse_mempool(mempool),
            checkpoints=checkpoints.get(),
            refresh=refresh,
            )


@app.route('/txpool')
def mempool():
    omq, oxend = omq_connection()
    info = FutureJSON(omq, oxend, 'rpc.get_info', 1)
    mempool = get_mempool_future(omq, oxend)

    return flask.render_template('mempool.html',
            info=info.get(),
            mempool=parse_mempool(mempool),
            )

@app.route('/service_nodes')
def sns():
    omq, oxend                    = omq_connection()
    info                          = FutureJSON(omq, oxend, 'rpc.get_info', 1)
    active, inactive              = get_sns(get_sns_future(omq, oxend), info)
    render_state: HTMLRenderState = get_render_state()

    return flask.render_template('service_nodes.html',
        render_state=render_state,
        info=info.get(),
        active_sns=active,
        active_swarms=len(set(x['swarm_id'] for x in active)),
        inactive_sns=inactive)

def tx_req(omq, oxend, txids, cache_key='single', **kwargs):
    return FutureJSON(omq, oxend, 'rpc.get_transactions', cache_seconds=10, cache_key=cache_key,
            args={
                "txs_hashes": txids,
                "decode_as_json": True, # Can drop once we no longer need Oxen 10 support
                "tx_extra": True,
                "tx_extra_raw": True,
                "prune": True,
                "stake_info": True,
                },
            **kwargs)

def sn_req(omq, oxend, pubkey, **kwargs):
    return FutureJSON(omq, oxend, 'rpc.get_service_nodes', 5, cache_key='single',
            args={"service_node_pubkeys": [pubkey]}, **kwargs
        )


def block_header_req(omq, oxend, hash_or_height, **kwargs):
    if isinstance(hash_or_height, int) or (len(hash_or_height) <= 10 and hash_or_height.isdigit()):
        return FutureJSON(omq, oxend, 'rpc.get_block_header_by_height', cache_key='single',
                args={ "height": int(hash_or_height) }, **kwargs)
    else:
        return FutureJSON(omq, oxend, 'rpc.get_block_header_by_hash', cache_key='single',
                args={ 'hash': hash_or_height }, **kwargs)


def block_with_txs_req(omq, oxend, hash_or_height, **kwargs):
    args = { 'get_tx_hashes': True }
    if isinstance(hash_or_height, int) or (len(hash_or_height) <= 10 and hash_or_height.isdigit()):
        args['height'] = int(hash_or_height)
    else:
        args['hash'] = hash_or_height

    return FutureJSON(omq, oxend, 'rpc.get_block', cache_key='single', args=args, **kwargs)

def sns_info(omq, oxend, name, sns_type):
    if sns_type == 2:
        name=name+'.loki'
    name_hash = nacl.hash.blake2b(name.encode(), encoder = nacl.encoding.Base64Encoder)

    return FutureJSON(omq,
                      oxend,
                      'rpc.ons_info',
                      args={'name_hash':name_hash.decode('ascii'), 'type': sns_type})


@app.route('/sns/<string:name>')
@app.route('/sns/<string:name>/<int:more_details>')
def show_sns(name, more_details=False):
    name = name.lower()
    omq, oxend = omq_connection()
    info = FutureJSON(omq, oxend, 'rpc.get_info', 1)

    if len(name) > 64 or not all(c.isalnum() or c in '_-' for c in name):
        return flask.render_template('not_found.html',
            info=info.get(),
            type='bad_search',
            id=name,
            )

    sns_types = {'session':0,'wallet':1,'lokinet':2}
    sns_data = {'name':name}
    SESSION_ENCRYPTED_LENGTH = 146  # If the encrypted value is not of expected character 
    WALLET_ENCRYPTED_LENGTH = 210   # length it is of HF15 and before.
    LOKINET_ENCRYPTED_LENGTH = 144  # The user must update their session mapping.

    for sns_type in sns_types:
        sns_info_res = sns_info(omq, oxend, name, sns_types[sns_type]).get()
        # Example:
        # {'result': {'<name_hash>': [{'encrypted_value': '...', 'owner': '...', 'txid': '...', 'type': 0, 'update_height': ...}]}, 'status': 'OK'}
        name_hash_key   = next(iter(sns_info_res['result']))
        name_hash_value = sns_info_res['result'][name_hash_key]
        if len(name_hash_value) == 0:
            # If returned with no data from the RPC
            if (sns_types[sns_type] == 2 and '-' in name and len(name) > 63) or (sns_types[sns_type] == 2 and '-' not in name and len(name) > 32):
                sns_data[sns_type] = False
            else:
                sns_data[sns_type] = True

        else:
            sns_info_res                    = name_hash_value[0]
            sns_data[sns_type]              = sns_info_res
            sns_data[sns_type]['name_hash'] = name_hash_key

            if len(sns_info_res['encrypted_value']) not in [SESSION_ENCRYPTED_LENGTH, WALLET_ENCRYPTED_LENGTH, LOKINET_ENCRYPTED_LENGTH]:
                # Encryption involves a much more expensive argon2-based calculation for HF15 registrations.
                # Owners should be notified they should update to the new encryption format.
                sns_data[sns_type] = sns_info_res
                sns_data[sns_type]['mapping'] = 'Owner needs to update their ID for mapping info.'

            else:
                # RPC returns encrypted_value as ciphertext and nonce concatenated.
                # The nonce is the last 48 characters of the encrypted value and the remainder of characters is the encrypted_value.
                nonce_received = sns_info_res['encrypted_value'][-48:]
                nonce = bytes.fromhex(nonce_received)

                # The ciphertext is the encrypted_value with the nonce taken away.
                ciphertext = bytes.fromhex(sns_info_res['encrypted_value'][:-48])

                # If sns type is lokinet we need to add .loki to the name before hashing.
                if sns_types[sns_type] == 2:
                    name+='.loki'

                # Calculate the blake2b hash of the lower-case full name
                name_hash = nacl.hash.blake2b(name.encode(),encoder = nacl.encoding.RawEncoder)

                # Decryption key: another blake2b hash, but this time a keyed blake2b hash where the first hash is the key
                decryption_key = nacl.hash.blake2b(name.encode(), key=name_hash, encoder = nacl.encoding.RawEncoder)

                # XChaCha20+Poly1305 decryption
                val = pysodium.crypto_aead_xchacha20poly1305_ietf_decrypt(ciphertext=ciphertext, ad=b'', nonce=nonce, key=decryption_key)

                if sns_types[sns_type] == 0:
                    sns_data[sns_type]['mapping'] = val.hex()
                    continue

                if sns_types[sns_type] == 1:
                    network = val[:1] # For mainnet, primary address.  Subaddress is \x74; integrated is \x73; testnet are longer.

                    if network == b'\x00':
                        network = b'\x72'

                    if network == b'\x01':
                        network = b'\x74'

                    if len(val) > 65:
                        network = b'\x73'

                    val = val[1:]
                    keccak_hash = keccak.new(digest_bits=256)
                    keccak_hash.update(network)
                    keccak_hash.update(val)
                    checksum = keccak_hash.digest()[0:4]

                    val = network + val + checksum

                    sns_data[sns_type]['mapping'] = base58.encode(val.hex())
                    continue

                if sns_types[sns_type] == 2:
                    # val will currently be the raw lokinet ed25519 pubkey (32 bytes).  We can convert it to the more
                    # common lokinet address (which is the same value but encoded in z-base-32) and convert the bytes to
                    # a string:
                    val = b32encode(val).decode()

                    # Python's regular base32 uses a different alphabet, so translate from base32 to z-base-32:
                    val = val.translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567",
                                                      "ybndrfg8ejkmcpqxot1uwisza345h769"))

                    # Base32 is also padded with '=', which isn't used in z-base-32:
                    val = val.rstrip('=')

                    # Finally slap ".loki" on the end:
                    val += ".loki"

                    sns_data[sns_type]['mapping'] = val
                    continue


    if more_details:
        formatter = HtmlFormatter(cssclass="syntax-highlight", style="paraiso-dark")
        more_details = {
                'details_css': formatter.get_style_defs('.syntax-highlight'),
                'details_html': highlight(json.dumps(sns_data, indent="\t"), JsonLexer(), formatter),
                }
    else:
        more_details = {}

    return flask.render_template('sns.html',
            info=info.get(),
            sns=sns_data,
            **more_details,
            )


@app.route('/sn/<hex64:pubkey>')
@app.route('/sn/<hex64:pubkey>/<int:more_details>')
def show_sn(pubkey, more_details=False):
    omq, oxend = omq_connection()
    info = FutureJSON(omq, oxend, 'rpc.get_info', 1)
    hfinfo = FutureJSON(omq, oxend, 'rpc.hard_fork_info', 10)
    sn = sn_req(omq, oxend, pubkey).get()
    quos = get_quorums_future(omq, oxend, info.get()['height'])


    if 'service_node_states' not in sn or not sn['service_node_states']:
        return flask.render_template('not_found.html',
                info=info.get(),
                type='sn',
                id=pubkey,
                )

    sn = sn['service_node_states'][0]
    # These are a bit non-trivial to properly calculate:

    # Number of staked contributions
    sn['num_contributions'] = sum(len(x["locked_contributions"]) for x in sn["contributors"] if "locked_contributions" in x)
    # Number of unfilled, reserved contribution spots:
    sn['num_reserved_spots'] = sum('reserved' in x and x["amount"] < x["reserved"] for x in sn["contributors"])
    # Available open contribution spots:
    sn['num_open_spots'] = 0 if sn.get('total_reserved', sn['total_contributed']) >= sn['staking_requirement'] else max(0, 4 - sn['num_contributions'] - sn['num_reserved_spots'])

    if more_details:
        formatter = HtmlFormatter(cssclass="syntax-highlight", style="paraiso-dark")
        more_details = {
                'details_css': formatter.get_style_defs('.syntax-highlight'),
                'details_html': highlight(json.dumps(sn, indent="\t", sort_keys=True), JsonLexer(), formatter),
                }
    else:
        more_details = {}

    return flask.render_template('sn.html',
            info=info.get(),
            hf=hfinfo.get(),
            sn=sn,
            quorums=get_quorums(quos),
            **more_details,
            )


@app.route('/qr/<hex64:pubkey>')
def qr_sn_pubkey(pubkey):
    qr = qrcode.QRCode(
        box_size=5,
        error_correction=qrcode.constants.ERROR_CORRECT_L,
    )
    qr.add_data(pubkey.upper())
    img = qr.make_image(
        fill_color="#00f782",
        back_color="#000000"
    )
    with BytesIO() as output:
        img.save(output, format="PNG")
        r = flask.make_response(output.getvalue())
    r.headers.set('Content-Type', 'image/png')
    return r


def parse_txs(txs_rpc):
    """Takes a tx_req(...).get() response and parses the embedded nested json into something useful

    This modifies the txs_rpc['txs'] values in-place.  Returns txs_rpc['txs'] if it exists, otherwise an empty list.
    """
    if 'txs' not in txs_rpc:
        return []

    for tx in txs_rpc['txs']:
        if 'type' not in tx and 'as_json' in tx:
            # Pre Oxen 11 scrammed the details into "as_json" that we have to parse again
            # We have serialized JSON data inside a field in the JSON, because of oxend's
            # multiple incompatible JSON generators 🤮:
            info = json.loads(tx["as_json"])
            del tx['as_json']
            # The "extra" field inside as_json is retardedly in per-byte integer values,
            # convert it to a hex string 🤮:
            info['tx_extra_raw'] = bytes_to_hex(info['extra'])
            del info['extra']
            tx.update(info)

    return txs_rpc['txs']


def get_block_txs_future(omq, oxend, block):
    hashes = []
    if 'tx_hashes' in block:
        hashes += block['tx_hashes']
    miner_tx = block['block_header'].get('miner_tx_hash')
    if miner_tx:
        hashes.append(miner_tx)
    if 'info' not in block:
        try:
            block['info'] = json.loads(block["json"])
            if 'miner_tx' in block['info']:
                # Doesn't include enough for us, we fetch it separately with extra interpretation instead
                del block['info']['miner_tx']
            del block["json"]
        except Exception as e:
            print("Something getting wrong: cannot parse block json for block {}: {}".format(block_height, e), file=sys.stderr)

    return tx_req(omq, oxend, hashes, cache_key='block')


@app.route('/block/<int:height>')
@app.route('/block/<int:height>/<int:more_details>')
@app.route('/block/<hex64:hash>')
@app.route('/block/<hex64:hash>/<int:more_details>')
def show_block(height=None, hash=None, more_details=False):
    omq, oxend = omq_connection()
    info = FutureJSON(omq, oxend, 'rpc.get_info', 1)
    hfinfo = FutureJSON(omq, oxend, 'rpc.hard_fork_info', 10)
    if height is not None:
        val = height
    elif hash is not None:
        val = hash

    block = None if val is None else block_with_txs_req(omq, oxend, val).get()
    if block is None:
        return flask.render_template("not_found.html",
                info=info.get(),
                hfinfo=hfinfo.get(),
                type='block',
                height=height,
                id=hash
                )

    next_block = None
    block_height = block['block_header']['height']
    txs = get_block_txs_future(omq, oxend, block)

    if info.get()['height'] > 1 + block_height:
        next_block = block_header_req(omq, oxend, '{}'.format(block_height + 1))

    if more_details:
        formatter = HtmlFormatter(cssclass="syntax-highlight", style="native")
        more_details = {
                'details_css': formatter.get_style_defs('.syntax-highlight'),
                'details_html': highlight(json.dumps(block, indent="\t", sort_keys=True), JsonLexer(), formatter),
                }
    else:
        more_details = {}

    transactions = [] if txs is None else parse_txs(txs.get()).copy()
    miner_tx = transactions.pop() if block['block_header'].get('miner_tx_hash') else None

    return flask.render_template("block.html",
            info=info.get(),
            hfinfo=hfinfo.get(),
            block_header=block['block_header'],
            block=block,
            miner_tx=miner_tx,
            transactions=transactions,
            next_block=next_block.get() if next_block else None,
            **more_details,
            )


@app.route('/block/latest')
def show_block_latest():
    omq, oxend = omq_connection()
    height = FutureJSON(omq, oxend, 'rpc.get_info', 1).get()['height'] - 1
    return flask.redirect(flask.url_for('show_block', height=height), code=302)


@app.route('/tx/<hex64:txid>')
@app.route('/tx/<hex64:txid>/<int:more_details>')
def show_tx(txid, more_details=False):
    omq, oxend = omq_connection()
    info = FutureJSON(omq, oxend, 'rpc.get_info', 1)
    txs = tx_req(omq, oxend, [txid]).get()

    if 'txs' not in txs or not txs['txs']:
        return flask.render_template('not_found.html',
                info=info.get(),
                type='tx',
                id=txid,
                )
    tx = parse_txs(txs)[0]

    # If this is a state change, see if we have the quorum stored to provide context
    testing_quorum = None
    if tx['version'] >= 4 and 'sn_state_change' in tx['extra']:
        testing_quorum = FutureJSON(omq, oxend, 'rpc.get_quorum_state', 60, cache_key='tx_state_change',
                args={ 'quorum_type': 0, 'start_height': tx['extra']['sn_state_change']['height'] })

    kindex_info = {} # { amount => { keyindex => {output-info} } }
    block_info_req: list[FutureJSON] = []
    if 'vin' in tx:
        if len(tx['vin']) == 1 and 'gen' in tx['vin'][0]:
            tx['coinbase'] = True
        elif tx['vin'] and config.enable_mixins_details:
            # Load output details for all outputs contained in the inputs
            outs_req = []
            for inp in tx['vin']:
                # Key positions are stored as offsets from the previous index rather than indices,
                # so de-delta them back into indices:
                if 'key_offsets' in inp['key'] and 'key_indices' not in inp['key']:
                    kis = []
                    inp['key']['key_indices'] = kis
                    kbase = 0
                    for koff in inp['key']['key_offsets']:
                        kbase += koff
                        kis.append(kbase)
                    del inp['key']['key_offsets']

            outs_req = [{"amount":inp['key']['amount'], "index":ki} for inp in tx['vin'] for ki in inp['key']['key_indices']]
            outputs = FutureJSON(omq, oxend, 'rpc.get_outs', args={
                'get_txid': True,
                'outputs': outs_req,
                }).get()
            if outputs and 'outs' in outputs and len(outputs['outs']) == len(outs_req):
                outputs = outputs['outs']

                # Also load block details for all of those outputs (we chunk these in 1k intervals
                # because this is the limit for this RPC endpoint)
                height_list: list[int] = []
                for o in outputs:
                    height_list.append(o['height'])
                    if len(height_list) >= 1000:
                        block_info_req.append(FutureJSON(omq, oxend, 'rpc.get_block_header_by_height', args={'heights': height_list}))
                        height_list.clear()
                if len(height_list) > 0:
                    block_info_req.append(FutureJSON(omq, oxend, 'rpc.get_block_header_by_height', args={'heights': height_list}))

                i = 0
                for inp in tx['vin']:
                    amount = inp['key']['amount']
                    if amount not in kindex_info:
                        kindex_info[amount] = {}
                    ki = kindex_info[amount]
                    for ko in inp['key']['key_indices']:
                        ki[ko] = outputs[i]
                        i += 1

    if more_details:
        formatter = HtmlFormatter(cssclass="syntax-highlight", style="paraiso-dark")
        more_details = {
                'details_css': formatter.get_style_defs('.syntax-highlight'),
                'details_html': highlight(json.dumps(tx, indent="\t", sort_keys=True), JsonLexer(), formatter),
                }
    else:
        more_details = {}

    block_info = {} # { height => {block-info} }
    for req in block_info_req:
        bi = req.get() if req else {}
        if 'block_headers' in bi:
            for bh in bi['block_headers']:
                block_info[bh['height']] = bh

    if testing_quorum:
        testing_quorum = testing_quorum.get()
    if testing_quorum:
        if 'quorums' in testing_quorum and testing_quorum['quorums']:
            testing_quorum = testing_quorum['quorums'][0]['quorum']
        else:
            testing_quorum = None

    return flask.render_template('tx.html',
            info=info.get(),
            tx=tx,
            kindex_info=kindex_info,
            block_info=block_info,
            testing_quorum=testing_quorum,
            **more_details,
            )


@app.route('/quorums')
def show_quorums():
    omq, oxend = omq_connection()
    info = FutureJSON(omq, oxend, 'rpc.get_info', 1)
    quos = get_quorums_future(omq, oxend, info.get()['height'])

    return flask.render_template('quorums.html',
            info=info.get(),
            quorums=get_quorums(quos)
            )


base32z_dict = 'ybndrfg8ejkmcpqxot1uwisza345h769'
base32z_map = {base32z_dict[i]: i for i in range(len(base32z_dict))}


@app.route('/search')
def search():
    omq, oxend = omq_connection()
    info = FutureJSON(omq, oxend, 'rpc.get_info', 1)
    val = (flask.request.args.get('value') or '').strip()
    if val and len(val) < 10 and val.isdigit(): # Block height
        return flask.redirect(flask.url_for('show_block', height=val), code=301)

    if val and len(val) == 58 and val.endswith(".snode") and val[51] in 'yoYO' and all(c in base32z_dict for c in val[0:52].lower()):
        v, bits = 0, 0
        for x in val[0:52].lower():
            v = (v << 5) | base32z_map[x]  # Arbitrary precision integers hurray!
        # The above loads 260 bytes (5 bits per char * 52 chars), but we only want 256:
        v >>= 4
        val = "{:64x}".format(v)

    if len(val) == 64:
        # Initiate all the lookups at once, then redirect to whichever one responds affirmatively
        snreq = sn_req(omq, oxend, val)
        blreq = block_header_req(omq, oxend, val, fail_okay=True)
        txreq = tx_req(omq, oxend, [val])

        sn = snreq.get()
        if sn and 'service_node_states' in sn and sn['service_node_states']:
            return flask.redirect(flask.url_for('show_sn', pubkey=val), code=301)

        bl = blreq.get()
        if bl and 'block_header' in bl and bl['block_header']:
            return flask.redirect(flask.url_for('show_block', hash=val), code=301)

        tx = txreq.get()
        if tx and 'txs' in tx and tx['txs']:
            return flask.redirect(flask.url_for('show_tx', txid=val), code=301)

    if val and len(val) <= 68 and val.endswith(".loki"):
        val = val.rstrip('.loki')

    # SNS can be of length 64 however with txids, and sn pubkey's being of length 64
    # I have removed it from the possible searches.
    if len(val) < 64 and all(c.isalnum() or c in '_-' for c in val):
        return flask.redirect(flask.url_for('show_sns', name=val), code=301)

    return flask.render_template('not_found.html',
            info=info.get(),
            type='bad_search',
            id=val,
            )


@app.route('/api/networkinfo')
def api_networkinfo():
    omq, oxend = omq_connection()
    info = FutureJSON(omq, oxend, 'rpc.get_info', 1)
    hfinfo = FutureJSON(omq, oxend, 'rpc.hard_fork_info', 10)

    info = info.get()
    data = {**info}
    hfinfo = hfinfo.get()
    data['current_hf_version'] = hfinfo['version']
    data['next_hf_height'] = hfinfo['earliest_height'] if 'earliest_height' in hfinfo else None
    return flask.jsonify({"data": data, "status": "OK"})


@app.route('/api/emission')
def api_emission():
    omq, oxend = omq_connection()
    info = FutureJSON(omq, oxend, 'rpc.get_info', 1)
    coinbase = FutureJSON(omq, oxend, 'admin.get_coinbase_tx_sum', 10, timeout=1, fail_okay=True,
            args={"height":0, "count":2**31-1}).get()
    if not coinbase:
        return flask.jsonify(None)
    info = info.get()
    return flask.jsonify({
        "data": {
            "blk_no": info['height'] - 1,
            "burn": coinbase["burn_amount"],
            "circulating_supply": coinbase["emission_amount"] - coinbase["burn_amount"],
            "coinbase": coinbase["emission_amount"] - coinbase["burn_amount"],
            "emission": coinbase["emission_amount"],
            "fee": coinbase["fee_amount"]
        },
        "status": "success"
    })


@app.route('/api/service_node_stats')
def api_service_node_stats():
    omq, oxend = omq_connection()
    info = FutureJSON(omq, oxend, 'rpc.get_info', 1)
    stakinginfo = FutureJSON(omq, oxend, 'rpc.get_staking_requirement', 30)
    sns = get_sns_future(omq, oxend)
    sns = sns.get()
    if 'service_node_states' not in sns:
        return flask.jsonify({"status": "Error retrieving SN stats"}), 500
    sns = sns['service_node_states']

    stats = {'active': 0, 'funded': 0, 'awaiting_contribution': 0, 'decommissioned': 0, 'staked': 0}
    for sn in sns:
        if sn['funded']:
            stats['funded'] += 1
            if sn['active']:
                stats['active'] += 1
            else:
                stats['decommissioned'] += 1
        else:
            stats['awaiting_contribution'] += 1
        stats['staked'] += sn['total_contributed']

    stats['staked'] /= 1_000_000_000
    stats['sn_reward'] = 16.5
    stats['sn_reward_interval'] = stats['active']
    stakinginfo = stakinginfo.get()
    stats['sn_staking_requirement_full'] = stakinginfo['staking_requirement'] / 1_000_000_000
    stats['sn_staking_requirement_min'] = stats['sn_staking_requirement_full'] / 4

    info = info.get()
    stats['height'] = info['height']
    return flask.jsonify({"data": stats, "status": "OK"})


@app.route('/api/circulating_supply')
def api_circulating_supply():
    omq, oxend = omq_connection()
    coinbase = FutureJSON(omq, oxend, 'admin.get_coinbase_tx_sum', 10, timeout=1, fail_okay=True,
            args={"height":0, "count":2**31-1}).get()
    return flask.jsonify((coinbase["emission_amount"] - coinbase["burn_amount"]) // 1_000_000_000 if coinbase else None)

def get_token_addr(type: NetworkType) -> str:
    result = '0x10Ea9E5303670331Bdddfa66A4cEA47dae4fcF3b' # Mainnet
    if type == NetworkType.Stagenet:
        result = '0x7D7fD4E91834A96cD9Fb2369E7f4EB72383bbdEd'
    return result

def get_reward_pool_addr(type: NetworkType) -> str:
    result = '0x11f040E89dFAbBA9070FFE6145E914AC68DbFea0' # Mainnet
    if type == NetworkType.Stagenet:
        result = '0xaAD853fE7091728dac0DAa7b69990ee68abFC636'
    return result

def get_service_node_rewards_addr(type: NetworkType) -> str:
    result = '0xC2B9fC251aC068763EbDfdecc792E3352E351c00' # Mainnet
    if type == NetworkType.Stagenet:
        result = '0x9d8aB00880CBBdc2Dcd29C179779469A82E7be35'
    return result

def get_service_node_contrib_factory_addr(type: NetworkType) -> str:
    result = '0x8129bE2D5eF7ACd39483C19F28DE86b7EF19DBCA' # Mainnet
    if type == NetworkType.Stagenet:
        result = '0x36Ee2Da54a7E727cC996A441826BBEdda6336B71'
    return result


def get_balance_of(rpc_url: str, token_addr: str, wallet_addr: str) -> float:
    assert wallet_addr.startswith("0x")
    assert token_addr.startswith("0x")
    assert len(wallet_addr) == 2 + (20 * 2)
    assert len(token_addr)  == 2 + (20 * 2)

    BALANCE_OF_FUNC_SELECTOR: str = "0x70a08231"                              # => keccak("balanceOf(address)")
    padded_address:           str = wallet_addr[2:].zfill(64)                 # Pad the wallet address (remove '0x' and pad to 64 characters)
    data:                     str = BALANCE_OF_FUNC_SELECTOR + padded_address # Construct the data payload for eth_call

    payload: dict = {
        "jsonrpc": "2.0",
        "method": "eth_call",
        "params": [ { "to": token_addr, "data": data }, "latest" ],
        "id": 1
    }

    result: float = 0
    try:
        response = requests.post(rpc_url, json=payload, headers={"Content-Type": "application/json"})
        response.raise_for_status()  # Raise an error for bad HTTP status codes
        json_result = response.json()

        if "error" in json_result: # Check for JSON-RPC errors
            raise Exception(f"Error querying balanceOf {wallet_addr} from token {token_addr} via {rpc_url}: {result['error']}")

        balance_hex = json_result["result"]
        balance     = int(balance_hex, 16) # Hex -> integer
        result      = balance
    except Exception as e:
        print(f"Error querying balanceOf 0x{wallet_addr} from token 0x{token_addr} via {rpc_url}: {e}")

    return result

def get_session_cache() -> ObserverSessionCache:
    # We use a cache provided by Flask which persists throughout the application lifetime instead of
    # the default, per-request lifetime of objects. This means we can re-use previously calculated
    # values.
    #
    # To achieve this we store a serialised dict of our "global" object that contains essentially
    # the state of the program that should persist throughout the lifetime of the application.
    #
    # This is stored in a cookie encrypted by the secret key we assigned at the start of the
    # program. This should work up to around 4KiB (which should be enough).
    if OBSERVER_SESSION_CACHE_KEY not in flask.session:
        flask.session[OBSERVER_SESSION_CACHE_KEY] = ObserverSessionCache().to_dict()
    result = ObserverSessionCache.from_dict(flask.session[OBSERVER_SESSION_CACHE_KEY])

    return result

def store_session_cache(cache: ObserverSessionCache):
    flask.session[OBSERVER_SESSION_CACHE_KEY] = cache.to_dict()

def get_network_type() -> NetworkType:
    cache: ObserverSessionCache = get_session_cache()
    if cache.network_type == NetworkType.Nil:
        omq, oxend          = omq_connection()
        info                = FutureJSON(omq, oxend, 'rpc.get_info', 1).get()
        if info is not None:
            if info['nettype'] == 'mainnet':
                cache.network_type = NetworkType.Mainnet
            else:
                cache.network_type = NetworkType.Stagenet
            store_session_cache(cache)

    result = cache.network_type
    return result

def get_render_state() -> HTMLRenderState:
    network_type: NetworkType      = get_network_type()
    result:       HTMLRenderState  = HTMLRenderState()
    result.balances                = get_contract_sesh_balances()
    result.sesh_circ_supply_atoms  = get_sesh_circulating_supply_atoms()
    # TODO: Since we query the staking backend for open nodes, it's possible to show it on the
    # explorer. For now, we just redirect them to the staking portal
    result.num_sn_awaiting_contrib = get_num_sn_awaiting_contrib()
    result.sn_rewards_addr         = get_service_node_rewards_addr(network_type)
    result.sn_contrib_factory      = get_service_node_contrib_factory_addr(network_type)
    result.rewards_pool_addr       = get_reward_pool_addr(network_type)
    result.sesh_token_addr         = get_token_addr(network_type)
    result.staking_portal_url      = config.staking_portal_url
    result.arbiscan_url            = "https://sepolia.arbiscan.io" if network_type == NetworkType.Stagenet else "https://arbiscan.io"
    return result

def get_contract_sesh_balances() -> ContractSESHBalances:
    network_type:     NetworkType = get_network_type()
    now:              float       = time.time()

    cache:                 ObserverSessionCache = get_session_cache()
    pool_secs_since:       float                = now - cache.reward_pool_sesh_balance_last_query_ts
    sn_rewards_secs_since: float                = now - cache.sn_rewards_sesh_balance_last_query_ts
    if pool_secs_since > 60 or sn_rewards_secs_since > 60:
        arbitrum_rpc_url: str = config.arbitrum_rpc_url if get_network_type() == NetworkType.Mainnet else config.arbitrum_sepolia_rpc_url
        token_addr:       str = get_token_addr(network_type)
        if pool_secs_since > 60:
            cache.reward_pool_sesh_balance               = get_balance_of(rpc_url=arbitrum_rpc_url, token_addr=token_addr, wallet_addr=get_reward_pool_addr(network_type))
            cache.reward_pool_sesh_balance_last_query_ts = now

        if sn_rewards_secs_since > 60:
            cache.sn_rewards_sesh_balance               = get_balance_of(rpc_url=arbitrum_rpc_url, token_addr=token_addr, wallet_addr=get_service_node_rewards_addr(network_type))
            cache.sn_rewards_sesh_balance_last_query_ts = now

        store_session_cache(cache)

    result: ContractSESHBalances    = ContractSESHBalances()
    result.reward_pool_sesh_balance = cache.reward_pool_sesh_balance
    result.sn_rewards_sesh_balance  = cache.sn_rewards_sesh_balance
    return result

def get_num_sn_awaiting_contrib() -> int:
    cache:      ObserverSessionCache = get_session_cache()
    now:        float                = time.time()
    secs_since: float                = now - cache.num_sn_awaiting_contrib_last_query_ts
    if secs_since > 10:
        OPEN_FOR_CONTRIBUTION: int = 1 # This is the IServiceNodeContribution.Status enum from the IServiceNodeRewards.sol
        url = config.staking_portal_url + "/api/ssb/contract/contribution"
        try:
            # Backends that predate the `status` filter ignore it and return every contract.
            response = requests.get(url, params={'status': OPEN_FOR_CONTRIBUTION})
            response.raise_for_status()  # Raise an error for bad HTTP status codes
            json_result = response.json()

            if 'contracts' in json_result:
                cache.num_sn_awaiting_contrib = 0
                contracts_array = json_result['contracts']

                for item in contracts_array:
                    if 'status' in item and item['status'] == OPEN_FOR_CONTRIBUTION:
                        cache.num_sn_awaiting_contrib += 1

        except Exception as e:
            print(f'Error querying number of SNs awaiting contribution from {url}: {e}')

        cache.num_sn_awaiting_contrib_last_query_ts = now
        store_session_cache(cache)

    return cache.num_sn_awaiting_contrib

def get_sesh_circulating_supply_atoms() -> int:
    session_cache: ObserverSessionCache = get_session_cache()
    now:           float                = time.time()
    secs_since                          = now - session_cache.circ_supply_last_query_ts

    if secs_since > 60: # Cache result for 60s
        session_cache.circ_supply_last_query_ts = now
        session_cache.circ_supply               = 240_000_000 * 10**SESH_DECIMALS

        # Subtract the tokens locked in the reward pool
        contracts                  = get_contract_sesh_balances() # Retrieve from cache
        session_cache.circ_supply -= contracts.reward_pool_sesh_balance
        # session_cache.circ_supply -= contracts.sn_rewards_sesh_balance

        # Subtract the tokens locked up in investors/contracts
        if get_network_type() == NetworkType.Mainnet:
            SEC_PER_DAY: float                             = 60 * 60 * 24
            SEC_PER_YEAR: float                            = SEC_PER_DAY * 365
            tge_ts                                         = 1747749600                  # Estimated to 21 May 2025 00:00
            lockup_a_staked_end_ts                         = tge_ts + (2 * SEC_PER_YEAR) # 2 year lockup

            lockup_b_linear_vesting_ts                     = tge_ts + (1 * SEC_PER_YEAR) # Vested after 1 year for 1 year
            lockup_b_linear_end_ts                         = tge_ts + (2 * SEC_PER_YEAR)

            lockup_d_long_term_commit_vesting_ts           = tge_ts + (1 * SEC_PER_YEAR) # Vested after 1 year for 2 years
            lockup_d_long_term_commit_end_ts               = tge_ts + (3 * SEC_PER_YEAR)

            lockup_f_short_term_staking_enabled_end_ts     = tge_ts + (90 * SEC_PER_DAY) # Unlocked after 90 days

            # NOTE: Lockup C is not specified here because we are calculating circulating supply by
            # subtracting from the total supply of 240 million tokens, so we only care about listing
            # the locked tokens and subtracting them from the initial supply to reach the circulating supply.
            #
            # Additionally, for the staking reward pool in lockup 'E', we instead of calculating
            # the linear emission rate we subtract the real-time balance of the reward pool (this
            # allows the circulating supply to account for when we top up the reward pool with more
            # tokens).
            project_treasury_session_nodes_lockup_a: int        = 15_000_000 * 10**SESH_DECIMALS
            project_treasury_session_contributors_lockup_d: int = 11_000_000 * 10**SESH_DECIMALS
            project_treasury_advisors_lockup_b: int             = 1_000_000  * 10**SESH_DECIMALS
            project_treasury_operational_lockup_d: int          = 27_000_000 * 10**SESH_DECIMALS

            ecosystem_and_community_fund_lockup_b: int          = 30_000_000 * 10**SESH_DECIMALS

            strategic_token_sale_lockup_a: int                  = 4_489_700  * 10**SESH_DECIMALS
            strategic_token_sale_lockup_b: int                  = 8_332_750  * 10**SESH_DECIMALS

            testnet_incentive_program_lockup_f: int             = 1_000_000  * 10**SESH_DECIMALS

            if now < lockup_a_staked_end_ts: # Lockup A
                total_locked               = strategic_token_sale_lockup_a + project_treasury_session_nodes_lockup_a
                session_cache.circ_supply -= total_locked

            if now < lockup_b_linear_end_ts: # Lockup B
                total_locked: int   = project_treasury_advisors_lockup_b + ecosystem_and_community_fund_lockup_b + strategic_token_sale_lockup_b;
                total_unlocked: int = 0
                if now > lockup_b_linear_vesting_ts:
                    vest_duration:            int = lockup_b_linear_end_ts - lockup_b_linear_vesting_ts
                    sesh_unlocked_per_second: int = int(total_locked / vest_duration)
                    total_unlocked:           int = int(lockup_b_linear_end_ts - now) * sesh_unlocked_per_second

                curr_locked: int           = total_locked - total_unlocked
                session_cache.circ_supply -= curr_locked

            if now < lockup_d_long_term_commit_end_ts: # Lockup D
                total_locked:   int = project_treasury_operational_lockup_d + project_treasury_session_contributors_lockup_d
                total_unlocked: int = 0

                if now > lockup_d_long_term_commit_vesting_ts:
                    vest_duration:            int = lockup_d_long_term_commit_end_ts - lockup_d_long_term_commit_vesting_ts
                    sesh_unlocked_per_second: int = int(total_locked / vest_duration)
                    total_unlocked:           int = int(lockup_d_long_term_commit_end_ts - now) * sesh_unlocked_per_second

                curr_locked: int           = total_locked - total_unlocked
                session_cache.circ_supply -= curr_locked

            if now < lockup_f_short_term_staking_enabled_end_ts: # Lockup F
                session_cache.circ_supply -= testnet_incentive_program_lockup_f

            # Before TGE (and consequently before the contract is seeded w/ the converted OXEN
            # stakes) we subtract the locked tokens via the SNL from the circulating supply.
            #
            # After the contract is seeded and the stakes are transferred as a SESH balance into the
            # reward pool then subtracting the SESH balance of the reward pool and the rewards
            # contract will account for locked tokens correctly.
            if now < tge_ts:
                omq, oxend = omq_connection()
                snl        = get_sns_future(omq, oxend).get()
                if snl is not None:
                    snl_states = snl['service_node_states'] if 'service_node_states' in snl else []
                    session_cache.circ_supply -= (25_000 * 10**SESH_DECIMALS) * len(snl_states)

        store_session_cache(session_cache)

    result = session_cache.circ_supply
    return result

@app.route('/api/sesh_circulating_supply')
def api_sesh_circulating_supply_atoms():
    supply          = get_sesh_circulating_supply_atoms()
    supply_decimals = str(decimal.Decimal(supply) / 10**SESH_DECIMALS)
    result          = flask.jsonify({'result': supply_decimals})
    return result

# FIXME: need better error handling here
@app.route('/api/transaction/<hex64:txid>')
def api_tx(txid):
    omq, oxend = omq_connection()
    tx = tx_req(omq, oxend, [txid]).get()
    txs = parse_txs(tx)
    return flask.jsonify({
        "status": tx['status'],
        "data": (txs[0] if txs else None),
        })

@app.route('/api/block/<int:height>')
@app.route('/api/block/<hex64:blkid>')
def api_block(blkid=None, height=None):
    omq, oxend = omq_connection()
    block = block_with_txs_req(omq, oxend, blkid if blkid is not None else height).get()
    txs = get_block_txs_future(omq, oxend, block)

    if 'block_header' in block:
        data = block['block_header'].copy()
        data["txs"] = parse_txs(txs.get()).copy()

    return flask.jsonify({
        "status": block['status'],
        "data": data,
        })

ticker_vs, ticker_vs_expires = [], None
ticker_cache, ticker_cache_expires = {}, None
@app.route('/api/prices')
@app.route('/api/price/<fiat>')
def api_price(fiat=None):
    global ticker_cache, ticker_cache_expires, ticker_vs, ticker_vs_expires
    # TODO: will need to change to 'oxen' when/if the ticker changes:
    ticker = 'loki-network'

    if not ticker_cache or not ticker_cache_expires or ticker_cache_expires < time.time():
        if not ticker_vs_expires or ticker_vs_expires < time.time():
            try:
                x = requests.get("https://api.coingecko.com/api/v3/simple/supported_vs_currencies").json()
                if x:
                    ticker_vs = x
                    ticker_vs_expires = time.time() + 300
            except RuntimeError as e:
                print("Failed to retrieve vs currencies: {}".format(e), file=sys.stderr)
                # ignore failure because we might have an old value that is still usable

        if not ticker_vs:
            raise RuntimeError("Failed to retrieve CoinGecko currency list")

        try:
            x = requests.get("https://api.coingecko.com/api/v3/simple/price?ids={}&vs_currencies={}".format(
                ticker, ",".join(ticker_vs))).json()
        except RuntimeError as e:
            print("Failed to retrieve prices: {}".format(e), file=sys.stderr)

        if not x or ticker not in x or not x[ticker]:
            raise RuntimeError("Failed to retrieve prices from CoinGecko")
        ticker_cache = x[ticker]
        ticker_cache_expires = time.time() + 60

    if fiat is None:
        return flask.jsonify(ticker_cache)
    else:
        fiat = fiat.lower()
        return flask.jsonify({ fiat: ticker_cache[fiat] } if fiat in ticker_cache else {})

@app.route("/staking-info")
@app.route("/staking-info/<operator_tag>/<contributor_tag>")
def staking_info(operator_tag=None, contributor_tag=None):
    omq, oxend = omq_connection()
    info = FutureJSON(omq, oxend, 'rpc.get_info', 1)
    sn_res = FutureJSON(omq, oxend, 'rpc.get_service_nodes', 60).get()

    operators = {}  # OP_WALLET: number_of_nodes_operated
    stakes = {}  # WALLET: list of (amount, bool) where bool=True if operator stake

    required = {}  # OP_WALLET: aggregate_staking_requirement (in atomic units)
    solo = {}  # OP_WALLET: count of solo nodes (fully staked by operator)
    control = {}  # OP_WALLET: total stake in operated nodes (in atomic units)

    total_staked = 0

    sns_list = sn_res.get('service_node_states')

    for sns in sns_list:
        operator = None
        for c in sns['contributors']:
            orig_addr = c['address']
            stakes.setdefault(orig_addr, [])
            total_staked += c['amount']

            op = False
            if operator is None:
                # This is the first contributor, hence the operator
                op = True
                operator = orig_addr
                operators.setdefault(orig_addr, 0)
                operators[orig_addr] += 1
                control.setdefault(operator, 0)
                solo.setdefault(orig_addr, 0)
                if c['amount'] == sns['staking_requirement']:
                    solo[orig_addr] += 1
                required.setdefault(orig_addr, 0)
                required[orig_addr] += sns['staking_requirement']

            stakes[orig_addr].append((c['amount'], op))
            control[operator] += c['amount']

    # Calculate operator stakes and total stakes (still in atomic units)
    operator_stakes = {w: sum(x[0] for x in s if x[1]) for w, s in stakes.items()}
    # For contributors, we only count non-operator stakes
    # i.e., we only sum amounts where op=False
    contributor_stakes = {w: sum(x[0] for x in s if not x[1]) for w, s in stakes.items()}
    contributor_nodes = {w: sum(1 for x in s if not x[1]) for w, s in stakes.items()}

    has_operator_tags = False
    has_contributor_tags = False

    operator_list = []
    for op in operators:
        staked_tokens = operator_stakes[op]
        tag = config.staking_info_tags.get(op, None)
        if tag is not None and not has_operator_tags:
            has_operator_tags = True
        operator_list.append({
            "address": op,
            "tag": tag,
            "num_nodes": operators[op],
            "staked": staked_tokens
        })

    contributor_list = []
    for w in stakes:
        # Only include in contributor list if there is at least one contribution as a non-operator
        if contributor_stakes[w] > 0:
            staked_tokens = contributor_stakes[w]
            tag = config.staking_info_tags.get(w, None)
            if tag is not None and not has_contributor_tags:
                has_contributor_tags = True
            contributor_list.append({
                "address": w,
                "tag": tag,
                "num_nodes": contributor_nodes[w],
                "staked": staked_tokens
            })

    # Sort operators by number_of_nodes desc, then staked desc, then address
    operator_list.sort(key=lambda x: (-x['num_nodes'], -x['staked'], x['address']))
    # Sort contributors by staked desc, then address
    contributor_list.sort(key=lambda x: (-x['staked'], x['address']))

    visible_operators = len(operator_list) if operator_tag == 'e' else 50
    visible_contributors = len(contributor_list) if contributor_tag == 'e' else 50

    return flask.render_template('staking_info.html',
                                 info=info.get(),
                                 operator_list=operator_list,
                                 contributor_list=contributor_list,
                                 total_staked=total_staked,
                                 total_nodes=len(sns_list),
                                 has_operator_tags=has_operator_tags,
                                 has_contributor_tags=has_contributor_tags,
                                 visible_operators=visible_operators,
                                 visible_contributors=visible_contributors
                                 )
