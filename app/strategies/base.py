# app/strategies/base.py
from __future__ import annotations
from typing import Dict, Any, List
import pandas as pd

Trade = Dict[str, Any]

class StrategyBase:
    name = "BASE"

    @staticmethod
    def default_params() -> Dict[str, Any]:
        return {}

    @staticmethod
    def prepare_df(df: pd.DataFrame, params: Dict[str, Any]) -> pd.DataFrame:
        """Enriquecer df (EMAs, filtros, etc.). Debe devolver df."""
        return df

    @staticmethod
    def generate_trades(df: pd.DataFrame, params: Dict[str, Any]) -> List[Trade]:
        """Dado el df ya preparado, devolver lista de trades."""
        raise NotImplementedError
