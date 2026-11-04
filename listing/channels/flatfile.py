#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""类目模板 xlsx 通道:没有任何 API 时的兜底。同一份输入导出整批 flat file,人到 Seller Central 上传。

在 channels.OFFLINE 里:引擎跳过 schema 拉取与预览,put 阶段只导文件、不碰店铺;状态到 exported 为止(回读归人)。
"""
from listing.channels.base import Channel, ChannelError


def _no_api(*a, **k):
    raise ChannelError("flatfile 通道没有接口:只能导出 xlsx 人传(预览/回读请配 API 通道,python3 -m listing.cli detect)")


class FlatfileChannel(Channel):
    name = "flatfile"
    tested = True

    search_product_types = get_product_type_definition = get_catalog_item = _no_api
    preview_listing = get_listing = get_inventory_summaries = _no_api
    put_listing = patch_listing = delete_listing = _no_api

    def export(self, inputs, out):
        from listing.submit.flatfile import write_many
        return write_many(inputs, out)
