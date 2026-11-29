from tools.realtime_benchmark import occupancy_summary


def test_visibility_report_uses_time_not_active_queue_or_number_of_samples():
    points=[{'elapsed':0,'occupancy':{'visible':0,'active':7},'shortfall_reason':'initial fill'},
            {'elapsed':1,'occupancy':{'visible':5,'active':5}},
            {'elapsed':5,'occupancy':{'visible':4},'shortfall_reason':'model busy'},
            {'elapsed':7,'occupancy':{'visible':6}}]
    result=occupancy_summary(points,5)
    assert result['target_met_seconds']==4
    assert result['observed_seconds']==7
    assert result['target_met_fraction']==4/7
    assert result['maximum_visible']==6
    assert result['shortfall_seconds']=={'initial fill':1,'model busy':2}


def test_legacy_target_and_no_samples_do_not_claim_occupancy_success():
    assert occupancy_summary([],5)['target_met_fraction'] is None
    assert occupancy_summary([{'elapsed':0},{'elapsed':5}],0)['target_met_fraction'] is None


def test_companion_and_manual_items_do_not_satisfy_five_ai_target():
    points=[{'elapsed':at,'occupancy':{'visible':7,'visible_by_origin':
            {'ai':1,'companion':1,'manual':4,'simulation':1}}} for at in (0,5)]
    ai=occupancy_summary(points,5,origin='ai')
    continuity=occupancy_summary(points,1,origin='automatic')
    assert ai['target_met_fraction']==0 and ai['maximum_visible']==1
    assert continuity['target_met_fraction']==1 and continuity['maximum_visible']==2
    unknown=occupancy_summary([{'elapsed':0,'occupancy':{'visible':99}},{'elapsed':5}],1,origin='ai')
    assert unknown['target_met_seconds']==0 and unknown['unclassified_seconds']==5
