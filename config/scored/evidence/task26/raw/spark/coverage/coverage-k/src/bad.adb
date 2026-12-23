package body Bad with SPARK_Mode is
procedure Broken (X, Y : in out Integer) is begin X := Y; end Broken;
procedure Also_Broken is A : Integer := 0; begin Broken (A, A); end Also_Broken;
end Bad;
