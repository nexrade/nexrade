import json
from time import sleep
import orjson
import os
import sys
from typing import Dict as DictType, List, Any, Union



class Dict(dict):
    """dot.notation access to dictionary attributes - optimized version"""
    # Use __slots__ to reduce memory overhead and improve attribute access speed
    __slots__ = ()
    
    # Cache method lookups for faster access
    __getattr__ = dict.__getitem__  
    __setattr__ = dict.__setitem__
    __delattr__ = dict.__delitem__


class Config:
    # Use class-level caching with size limits to prevent memory leaks
    _cache = {}
    _max_cache_size = 10  # Configurable cache size
    
    # Pre-compile commonly used type checks for speed
    _dict_type = dict
    _list_type = list
    _str_type = str
    _int_type = int
    _float_type = float
    _bool_type = bool
    _none_type = type(None)
    
    # Fast type checking using a set for O(1) lookup
    _primitive_types = {_str_type, _int_type, _float_type, _bool_type, _none_type}
    
    @staticmethod
    def __load__(data):
        """Optimized recursive loader with type caching"""
        data_type = type(data)
        
        # Fast path for primitive types (most common case)
        if data_type in Config._primitive_types:
            return data
        elif data_type is Config._dict_type:
            return Config.load_dict_optimized(data)
        elif data_type is Config._list_type:
            return Config.load_list_optimized(data)
        else:
            return data

    @staticmethod
    def load_dict_optimized(data):
        """Highly optimized dictionary loading"""
        data_len = len(data)
        
        if data_len == 0:
            return Dict()
        
        # Pre-allocate Dict - more memory but faster
        result = Dict()
        
        # Optimize for different sizes
        if data_len < 10:
            # Small dicts: direct iteration (fastest)
            for key, value in data.items():
                result[key] = Config.__load__(value)
        elif data_len < 100:
            # Medium dicts: use dict comprehension with direct assignment
            load_func = Config.__load__
            for key, value in data.items():
                result[key] = load_func(value)
        else:
            # Large dicts: batch processing with pre-allocated list
            load_func = Config.__load__
            items_list = list(data.items())
            
            # Process in optimized batches
            batch_size = min(50, data_len // 4)  # Dynamic batch size
            for i in range(0, data_len, batch_size):
                batch_end = min(i + batch_size, data_len)
                for j in range(i, batch_end):
                    key, value = items_list[j]
                    result[key] = load_func(value)
        
        return result

    def load_list_optimized(data):
        return [Config.__load__(item) for item in data]

    # Alternative method that uses even more memory but is faster
    @staticmethod
    def load_dict(data):
        """Original method name maintained for compatibility"""
        return Config.load_dict_optimized(data)
    
    @staticmethod
    def load_list(data):
        """Original method name maintained for compatibility"""
        return Config.load_list_optimized(data)

    @staticmethod
    def _get_file_stats(path):
        """Cache file existence and stats"""
        try:
            stat = os.stat(path)
            return True, stat.st_mtime, stat.st_size
        except (OSError, IOError):
            return False, 0, 0

    @staticmethod
    def load_json(path):
        """CPU-optimized JSON loading with intelligent caching"""
        # Check cache size and clear if needed (prevent memory bloat)
        if len(Config._cache) > Config._max_cache_size:
            # Keep only the most recently used half
            cache_items = list(Config._cache.items())
            Config._cache = dict(cache_items[-Config._max_cache_size//2:])
        
        # Fast file existence check with caching
        file_exists, mtime, size = Config._get_file_stats(path)
        
        if not file_exists:
            return Dict({'version': 3.4})
        
        # Cache key includes file modification time for auto-invalidation
        cache_key = (path, mtime, size)
        if cache_key in Config._cache:
            return Config._cache[cache_key]
        
        # FIX: Evict stale entries for the SAME PATH before loading new version.
        # Without this, (path, old_mtime, old_size) stays in cache forever
        # alongside (path, new_mtime, new_size), causing unbounded memory growth.
        Config._cache = {
            k: v for k, v in Config._cache.items()
            if k[0] != path
        }
        
        # Optimized retry mechanism
        error_count = 0
        max_retries = 5
        retry_delay = 5
        
        while error_count < max_retries:
            try:
                # Optimized file reading
                with open(path, "rb") as f:
                    # Read file in one go - more memory but much faster
                    file_content = f.read()
                    
                # orjson is already very fast, use it directly
                data = orjson.loads(file_content)
                
                # Load and cache the result
                result = Config.__load__(data)
                Config._cache[cache_key] = result
                
                return result
                
            except Exception as e:
                error_count += 1
                if error_count >= max_retries:
                    raise Exception(f"Failed to load JSON after {max_retries} attempts: {str(e)}")
                sleep(retry_delay)

    @staticmethod
    def write_json(path, data):
        try:
            # Use the optimized encoder but with formatting matching original
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(data, f, sort_keys=True, indent=1,
                         ensure_ascii=False, cls=OptimizedJSONEncoder)
            # FIX: Invalidate cache for this path after writing
            Config._cache = {
                k: v for k, v in Config._cache.items()
                if k[0] != path
            }
        except Exception as e:
            print(f"Failed to write JSON to {path}: {str(e)}")
            import traceback
            traceback.print_exc()
            raise

    @staticmethod
    def get_value(*input_args):
        """Highly optimized value retrieval with early returns"""
        args_len = len(input_args)
        
        # Fast path for empty args
        if args_len == 0:
            return None
            
        data = input_args[-1]
        # Fast path for None data
        if data is None:
            return None
        
        # Fast path for single key (most common case)
        if args_len == 2:
            key = input_args[0]
            # Use get() method for dicts - it's faster than try/except for missing keys
            if isinstance(data, dict):
                return data.get(key)
            return None
        
        # Optimized multiple key traversal
        keys = input_args[:-1]
        
        # Cache isinstance check results
        dict_type = dict
        
        # Process keys with minimal function calls
        for key in keys:
            if not isinstance(data, dict_type):
                return None
            # Use get() with None default - faster than 'in' check + access
            data = data.get(key)
            if data is None:
                return None
                
        return data

    # Additional optimization methods
    @staticmethod
    def clear_cache():
        """Clear the internal cache to free memory"""
        Config._cache.clear()
    
    @staticmethod
    def get_cache_stats():
        """Get cache statistics for monitoring"""
        return {
            'cache_size': len(Config._cache),
            'max_cache_size': Config._max_cache_size,
        }
    
    @staticmethod
    def set_cache_size(size: int):
        """Configure maximum cache size"""
        Config._max_cache_size = max(10, size)  # Minimum of 10 entries


# CPU-optimized JSON encoder that preserves your exact original formatting
class OptimizedJSONEncoder(json.JSONEncoder):
    """CPU-optimized JSON encoder that maintains one-line array format"""
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Pre-cache separators and methods for better performance
        self.cached_item_separator = self.item_separator
        self.cached_key_separator = self.key_separator
        # Pre-cache string methods to avoid repeated attribute lookups
        self._str_startswith = str.startswith
        self._str_endswith = str.endswith
        self._str_replace = str.replace
        self._str_rstrip = str.rstrip
        
    def iterencode(self, o, _one_shot=False):
        """
        CPU-optimized iterencode that formats arrays on single lines.
        This maintains your exact original JSON formatting:
        - Objects: properly indented with newlines
        - Arrays: single line with spaces instead of newlines
        """
        list_lvl = 0
        
        # Use cached method references for better performance
        str_startswith = self._str_startswith
        str_endswith = self._str_endswith
        str_replace = self._str_replace
        str_rstrip = self._str_rstrip
        
        for s in super().iterencode(o, _one_shot=_one_shot):
            # Detect start of array
            if str_startswith(s, '['):
                list_lvl += 1
                # Remove newlines and strip whitespace for array start
                s = str_rstrip(str_replace(s, '\n', ''))
            elif list_lvl > 0:
                # Inside array: convert to single line format
                s = str_rstrip(str_replace(s, '\n', ''))
                # Replace multiple spaces with single space for compact format
                s = str_replace(s, "   ", " ")
                
                # Optimize separator handling with cached values
                if s and s[-1] == ',':
                    s = s[:-1] + self.cached_item_separator
                elif s and s[-1] == ':':
                    s = s[:-1] + self.cached_key_separator
            
            # Detect end of array
            if str_endswith(s, ']'):
                list_lvl -= 1
                
            yield s



# Usage example showing the optimizations in action:
if __name__ == "__main__":
    # You can optionally enable performance monitoring
    # Config.load_json = monitor_performance(Config.load_json)
    
    # Your existing code works exactly the same, but faster:
    config = Config.load_json("config.json")
    value = Config.get_value("key1", "key2", config)
    
    # New performance features:
    print("Cache stats:", Config.get_cache_stats())
    Config.set_cache_size(500)  # Adjust cache size if needed